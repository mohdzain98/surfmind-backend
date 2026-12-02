# Copyright (c) 2025 Mohd Zain. SurfMind Backend.
# Licensed under the PolyForm Noncommercial License 1.0.0 (see LICENSE).
# Commercial use requires a separate license: https://surfmind.docschat.in/contact

"""Core retrieval orchestration for SurfMind RAG flows.
Provides synchronous and streaming pipelines for search.
Includes a mock streamer to test UI progress handling.
"""

import asyncio
import time
from typing import Any, AsyncGenerator, Dict, Generator, List, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models import LLMUsage
from src.models.core import Document, SearchRequest, SearchResponse
from src.services.core_service.fast_search import (
    apply_threshold,
    clamp_max_results,
    resolve_preset,
    serialize_fast_result,
)
from src.services.core_service.rag import HybridRAGService, LLMRag
from src.services.llm_service.llm_provider import LLMProvider
from src.services.post_processing_service.post_processing import PostProcessing
from src.services.sync_service.sync import get_device_names
from src.services.task_detection_service.task_detection import TaskRequestDetector
from src.utility.logger import AppLogger
from src.utility.settings import settings

logger = AppLogger.get_logger(__name__)

# Fixed server-side text (the detector only flags a task request, it never
# writes user-facing copy) so the wording stays consistent and reviewable.
TASK_REQUEST_NOTICE = (
    "SurfMind finds pages from your browsing history and bookmarks — it "
    "can't summarize, rewrite, or make bullet points of a page. Here's what "
    "it found related to your query."
)


class CoreRetrieval:
    """Coordinate retrieval, LLM calls, parsing, and post-processing.
    Builds documents from user data and delegates retrieval to RAG services.
    """

    def __init__(self):
        """Initialize shared service dependencies for the RAG pipeline.
        Wires up LLM provider, post-processing, and retriever components.
        """
        self.llm_client = LLMProvider()
        self.post_processing = PostProcessing()
        self.rag = HybridRAGService()
        self.llm_rag = LLMRag()
        self.task_detector = TaskRequestDetector(llm_provider=self.llm_client)

    def _start_task_detection(self, query: str) -> asyncio.Task:
        """Kick off task-request detection so it runs alongside retrieval
        and post-processing instead of adding its own latency."""
        return asyncio.create_task(self.task_detector.detect(query))

    async def _resolve_notice(
        self, detection: asyncio.Task, db: AsyncSession, user_id: str
    ) -> Optional[str]:
        """Await detection, record its usage, and map it to the notice."""
        is_task, usage = await detection
        await self._record_llm_usage(db, user_id, [("task_detection", usage)])
        return TASK_REQUEST_NOTICE if is_task else None

    def _matches_folder(self, item_folder: str, folder: str) -> bool:
        """True if `item_folder` is `folder` itself or nested under it.

        Folder paths are stored/sent as `"Bookmarks bar / Work / Reading"`
        — a prefix check on `folder + " / "` (not a plain `startswith`)
        stops `"Bookmarks bar 2"` from matching a filter of
        `"Bookmarks bar"`.
        """
        return item_folder == folder or item_folder.startswith(folder + " / ")

    def _build_parent_documents(
        self,
        history: List[dict[str, str]],
        flag: str,
        folder: Optional[str] = None,
    ) -> List[Document]:
        """Convert raw history items into parent Document objects.
        Maps fields to metadata used by retrieval and post-processing.
        `folder` (bookmark-only) restricts this to that folder and
        everything nested under it — ignored for flag="history".
        Returns a list of parent-level documents for chunking.
        """
        docs: List[Document] = []
        for item in history:
            if folder and flag == "bookmark":
                if not self._matches_folder(item.get("folder", "") or "", folder):
                    continue
            title = item.get("title", "")
            # Mirrors ingestion_service._default_heading_path exactly — must
            # match what's persisted in Postgres so pgvector hits for the
            # same section merge onto this same parent instead of duplicating.
            heading_path = item.get("heading_path")
            if not heading_path:
                heading_path = [] if flag == "bookmark" else ([title] if title else [])
            docs.append(
                Document(
                    page_content=item.get("content", ""),
                    metadata={
                        "source": item.get("url", ""),
                        "date": item.get("date", ""),
                        "title": title,
                        "domain": item.get("domain", ""),
                        "folder": item.get("folder", ""),
                        "type": flag,
                        "heading_path": heading_path,
                        "heading_level": item.get("heading_level"),
                        "section_index": item.get("section_index"),
                        "page_type": item.get("page_type"),
                    },
                )
            )

        return docs

    def _empty_response(
        self, message: str, notice: Optional[str] = None
    ) -> SearchResponse:
        """Create a standardized empty SearchResponse with a message.
        Used when no history or no relevant data is found.
        """
        return SearchResponse(
            success=False,
            result=message,
            format=None,
            model=None,
            docs=[],
            notice=notice,
        )

    def _stream_event(self, step: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Wrap streaming payloads in a consistent step envelope.
        Keeps the SSE payload format stable for UI consumption.
        Returns a JSON-serializable dictionary.
        """
        return {"step": step, "data": data}

    def _print_docs(self, label: str, docs: List) -> None:
        """Debug-print a bounded preview of retrieval/post-processing docs.

        Accepts either `Document` objects (retrieval output) or the plain
        dicts post-processing returns — both carry `content`/`metadata`.
        """
        summaries = []
        for doc in docs:
            content, metadata = (
                (doc.get("content", ""), doc.get("metadata", {}))
                if isinstance(doc, dict)
                else (doc.page_content, doc.metadata)
            )
            summaries.append(
                {
                    "source": metadata.get("source"),
                    "heading_path": metadata.get("heading_path"),
                    "preview": content[:150],
                }
            )
        logger.print(label, {"count": len(docs), "docs": summaries})

    async def _record_llm_usage(
        self,
        db: AsyncSession,
        user_id: str,
        entries: List[Tuple[str, Optional[Dict[str, Any]]]],
    ) -> None:
        """Best-effort persist of `LLMUsage` rows for this request.

        `entries` is `(use_case, usage_dict_or_None)` — `None` for a corpus
        that had nothing to post-process (`_safe_post_process` short-circuits
        without calling the LLM). Never raises into the caller — a failure to
        record usage must never affect the actual search response.
        """
        try:
            account_id = int(user_id)
        except (TypeError, ValueError):
            account_id = None
        try:
            for use_case, usage in entries:
                if not usage:
                    continue
                db.add(
                    LLMUsage(
                        use_case=use_case,
                        provider=usage.get("provider", ""),
                        model=usage.get("model", ""),
                        input_tokens=usage.get("input_tokens", 0),
                        output_tokens=usage.get("output_tokens", 0),
                        sync_account_id=account_id,
                    )
                )
            await db.commit()
        except Exception as exc:
            logger.warning("Failed to record LLM usage: %s", exc)

    async def invoke_rag(
        self,
        data: SearchRequest,
        history: List[dict],
        user_id: str,
        db: AsyncSession,
    ) -> SearchResponse:
        """Run the full RAG pipeline and return a final response.

        `user_id` is the resolved sync account id (not necessarily the raw
        browser id in `data.user_id`) — it's what scopes Postgres retrieval.
        Returns a SearchResponse ready for API consumption.
        """
        ques = data.query
        flag = data.flag
        folder = data.folder if flag == "bookmark" else None
        detection = self._start_task_detection(ques)
        parent_docs = self._build_parent_documents(
            history=history, flag=flag, folder=folder
        )
        # No early return on an empty parent_docs — that's only this
        # browser's Redis-cached view (cold cache, or a different linked
        # browser's sync most recently overwrote the shared key) and
        # retrieve_parents still runs pgvector against Postgres's full,
        # authoritative account data regardless.

        # List of combined docs from bm25 and pgvector
        retrieved_parents = await self.rag.retrieve_parents(
            query=ques,
            parent_docs=parent_docs,
            user_id=user_id,
            flag=flag,
            db=db,
            folder=folder,
        )
        if not retrieved_parents:
            logger.warning("No relevant data found")
            notice = await self._resolve_notice(detection, db, user_id)
            return self._empty_response("No relevant data found", notice=notice)
        self._print_docs("retrieval output", retrieved_parents)

        top_doc = retrieved_parents[0]
        context = top_doc.page_content
        source = top_doc.metadata.get("source")
        date = top_doc.metadata.get("date")

        result, model, rag_usage = self.llm_rag.safe_invoke_llm_response(
            context=context, date=date, url=source, flag=flag
        )
        logger.print("final answer", {"model": model, "result": result})
        pchain = self.llm_rag.structure(flag=flag)
        finalOutput = pchain.invoke({"content": result})
        final_docs, pp_usage = self.post_processing.post_process(
            ques=ques, docs=retrieved_parents
        )
        self._print_docs("post-processing output", final_docs)
        await self._record_llm_usage(
            db, user_id, [("rag", rag_usage), ("post_processing", pp_usage)]
        )
        notice = await self._resolve_notice(detection, db, user_id)
        if not final_docs:
            logger.warning("No relevant data found after post processing")
            return self._empty_response("No relevant data found", notice=notice)
        res = SearchResponse(
            success=True,
            result=result,
            format=finalOutput,
            model=model,
            docs=final_docs,
            notice=notice,
        )
        return res

    async def stream_rag(
        self,
        data: SearchRequest,
        history: List[dict[str, str]],
        user_id: str,
        db: AsyncSession,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Stream progress events for each major RAG pipeline step.

        `user_id` is the resolved sync account id used to scope Postgres
        retrieval. Enables SSE clients to show intermediate status updates.
        """
        ques = data.query
        flag = data.flag
        folder = data.folder if flag == "bookmark" else None
        detection = self._start_task_detection(ques)
        parent_docs = self._build_parent_documents(
            history=history, flag=flag, folder=folder
        )
        # Same as invoke_rag — no early return on an empty parent_docs;
        # retrieve_parents still runs pgvector against Postgres regardless.

        retrieved_parents = await self.rag.retrieve_parents(
            query=ques,
            parent_docs=parent_docs,
            user_id=user_id,
            flag=flag,
            db=db,
            folder=folder,
        )
        yield self._stream_event(
            "retrieved_parents",
            {"count": len(retrieved_parents)},
        )
        if not retrieved_parents:
            notice = await self._resolve_notice(detection, db, user_id)
            res = self._empty_response("No relevant data found", notice=notice)
            yield self._stream_event("final", res.dict())
            return
        self._print_docs("retrieval output", retrieved_parents)

        validated_docs, pp_usage = self.post_processing.post_process(
            ques=ques, docs=retrieved_parents
        )
        notice = await self._resolve_notice(detection, db, user_id)
        self._print_docs("post-processing output", validated_docs)
        yield self._stream_event(
            "post_processing",
            {"validated_docs": len(validated_docs)},
        )
        if len(validated_docs) == 0:
            res = self._empty_response(message="No relevant data found", notice=notice)
            yield self._stream_event("final", res.dict())
            return

        top_doc: dict = validated_docs[0]
        context = top_doc.get("content", "")
        source = top_doc.get("metadata", {}).get("source", "")
        date = top_doc.get("metadata", {}).get("date", None)

        result, model, rag_usage = self.llm_rag.safe_invoke_llm_response(
            context=context, date=date, url=source, flag=flag
        )
        await self._record_llm_usage(
            db, user_id, [("rag", rag_usage), ("post_processing", pp_usage)]
        )
        logger.print("final answer", {"model": model, "result": result})
        yield self._stream_event(
            "llm_response",
            {"text": result, "model": model},
        )

        pchain = self.llm_rag.structure(flag=flag)
        final_output = pchain.invoke({"content": result})
        yield self._stream_event(
            "output_parser",
            {"format": final_output},
        )

        # final_docs = self.post_processing.post_process(
        #     ques=ques, url=source, docs=retrieved_parents
        # )
        # yield self._stream_event(
        #     "post_processing",
        #     {"validated_docs": len(final_docs)},
        # )

        # if not final_docs:
        #     logger.warning("No relevant data found after post processing")
        #     res = self._empty_response("No relevant data found")
        #     yield self._stream_event("final", res.model_dump())
        #     return

        res = SearchResponse(
            success=True,
            result=result,
            format=final_output,
            model=model,
            docs=validated_docs,
            notice=notice,
        )
        yield self._stream_event("final", res.model_dump())

    async def stream_combined_rag(
        self,
        data: SearchRequest,
        history: List[dict],
        bookmarks: List[dict],
        user_id: str,
        db: AsyncSession,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Stream combined history+bookmark search progress via SSE.

        `user_id` is the resolved sync account id used to scope Postgres
        retrieval. Runs retrieval on each corpus so both sources are
        guaranteed representation (k results each), then interleaves them
        before post-processing.
        """
        ques = data.query
        detection = self._start_task_detection(ques)
        history_docs = self._build_parent_documents(history=history, flag="history")
        bookmark_docs = self._build_parent_documents(
            history=bookmarks, flag="bookmark", folder=data.folder
        )
        # No early return when both are empty — that's only this browser's
        # Redis-cached view; retrieve_parents still runs pgvector against
        # Postgres's full account data for each flag regardless.

        async def _safe_retrieve(
            docs: List[Document], flag: str, folder: Optional[str] = None
        ) -> List[Document]:
            try:
                return await self.rag.retrieve_parents(
                    query=ques,
                    parent_docs=docs,
                    user_id=user_id,
                    flag=flag,
                    db=db,
                    folder=folder,
                )
            except Exception as exc:
                logger.warning("Retrieval failed for corpus: %s", exc)
                return []

        # Sequential, not concurrent: both calls share one AsyncSession, and
        # SQLAlchemy's AsyncSession isn't safe for concurrent use. Each call
        # is scoped to its own flag so a bookmark page can't surface via the
        # history-seeded call (or vice versa) — full history+bookmark
        # coverage comes from making both calls, not from either call being
        # unscoped.
        history_parents = await _safe_retrieve(history_docs, flag="history")
        bookmark_parents = await _safe_retrieve(
            bookmark_docs, flag="bookmark", folder=data.folder
        )

        total_retrieved = len(history_parents) + len(bookmark_parents)
        yield self._stream_event("retrieved_parents", {"count": total_retrieved})
        self._print_docs("retrieval output (history)", history_parents)
        self._print_docs("retrieval output (bookmarks)", bookmark_parents)

        if not history_parents and not bookmark_parents:
            notice = await self._resolve_notice(detection, db, user_id)
            res = self._empty_response("No relevant data found", notice=notice)
            yield self._stream_event("final", res.dict())
            return

        # Post-process each source independently and sequentially.
        # Bookmark content is sparse (title only), so judging it alongside
        # richer history results causes the LLM to unfairly drop bookmarks.
        # Separate evaluation gives each source a fair relevance check.
        # Sequential (not parallel) to avoid simultaneous LLM calls hitting
        # rate limits — each corpus is ≤3 docs so the latency cost is small.
        def _safe_post_process(docs):
            if not docs:
                return [], None
            try:
                return self.post_processing.post_process(ques=ques, docs=docs)
            except Exception as exc:
                logger.warning("Post-processing failed for corpus: %s", exc)
                return [], None

        validated_history, pp_usage_history = _safe_post_process(history_parents)
        validated_bookmarks, pp_usage_bookmarks = _safe_post_process(bookmark_parents)
        notice = await self._resolve_notice(detection, db, user_id)

        # Merge: history first, then bookmarks (Popup.js re-splits by metadata.type)
        validated_docs = validated_history + validated_bookmarks
        self._print_docs("post-processing output", validated_docs)
        yield self._stream_event(
            "post_processing", {"validated_docs": len(validated_docs)}
        )

        if not validated_docs:
            res = self._empty_response(
                "No relevant data found after filtering", notice=notice
            )
            yield self._stream_event("final", res.dict())
            return

        top_doc: dict = validated_docs[0]
        context = top_doc.get("content", "")
        source = top_doc.get("metadata", {}).get("source", "")
        date = top_doc.get("metadata", {}).get("date", None)

        result, model, rag_usage = self.llm_rag.safe_invoke_llm_response(
            context=context, date=date, url=source, flag="combined"
        )
        await self._record_llm_usage(
            db,
            user_id,
            [
                ("rag", rag_usage),
                ("post_processing", pp_usage_history),
                ("post_processing", pp_usage_bookmarks),
            ],
        )
        logger.print("final answer", {"model": model, "result": result})
        yield self._stream_event("llm_response", {"text": result, "model": model})

        pchain = self.llm_rag.structure(flag="combined")
        final_output = pchain.invoke({"content": result})
        yield self._stream_event("output_parser", {"format": final_output})

        res = SearchResponse(
            success=True,
            result=result,
            format=final_output,
            model=model,
            docs=validated_docs,
            notice=notice,
        )
        yield self._stream_event("final", res.model_dump())

    async def stream_fast_search(
        self,
        data: SearchRequest,
        history: List[dict],
        bookmarks: List[dict],
        user_id: str,
        db: AsyncSession,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Stream Fast mode's progress/result via SSE — retrieval only.

        No `PostProcessing`/`LLMRag` stages and no LLM calls at all,
        unlike `stream_rag`/`stream_combined_rag` — results come straight
        from `HybridRAGService.retrieve_parents`, filtered by the user's
        strictness preset instead of an LLM judge. Reuses the same hybrid
        retrieval (BM25 + pgvector, folder filters, per-page dedup) as
        Standard mode; only what happens *after* retrieval differs. See
        `docs/task_and_plans/done/fast_mode.md`.
        """
        preset_name, preset = resolve_preset(data.fast_strictness)
        max_results = clamp_max_results(data.max_results, preset["max_results"])
        retrieve_k = settings.fast_mode_max_results_cap

        async def _retrieve_flag(
            items: List[dict], flag: str, folder: Optional[str] = None
        ) -> List[Tuple[Document, float]]:
            docs = self._build_parent_documents(history=items, flag=flag, folder=folder)
            parents = await self.rag.retrieve_parents(
                query=data.query,
                parent_docs=docs,
                user_id=user_id,
                flag=flag,
                db=db,
                folder=folder,
                k_override=retrieve_k,
            )
            return apply_threshold(parents, preset)

        retrieval_start = time.monotonic()
        if data.flag == "combined":
            # Thresholded independently per flag, same reasoning as
            # stream_combined_rag's separate post-processing passes — a
            # weak bookmark corpus shouldn't be crowded out by a stronger
            # history one before each gets its own fair floor.
            history_scored = await _retrieve_flag(history, flag="history")
            bookmark_scored = await _retrieve_flag(
                bookmarks, flag="bookmark", folder=data.folder
            )
            scored = history_scored[:max_results] + bookmark_scored[:max_results]
        else:
            folder = data.folder if data.flag == "bookmark" else None
            scored = (await _retrieve_flag(history, flag=data.flag, folder=folder))[
                :max_results
            ]
        retrieval_ms = int((time.monotonic() - retrieval_start) * 1000)
        logger.print(
            "fast search retrieval",
            {"retrieval_ms": retrieval_ms, "candidates_kept": len(scored)},
        )

        yield self._stream_event("retrieved_parents", {"count": len(scored)})

        other_browser_uuids = {
            doc.metadata.get("source_browser_uuid")
            for doc, _ in scored
            if doc.metadata.get("source_browser_uuid")
            and doc.metadata.get("source_browser_uuid") != data.user_id
        }
        device_names = await get_device_names(list(other_browser_uuids), db)

        results = [
            serialize_fast_result(doc, similarity, data.user_id, device_names)
            for doc, similarity in scored
        ]
        final_payload = {
            "mode": "fast",
            "results": results,
            "no_match": len(results) == 0,
            "fast_strictness": preset_name,
        }
        yield self._stream_event("final", final_payload)

    def mock_stream_rag(
        self,
        data,
        history,
    ) -> Generator[Dict[str, Any], None, None]:
        """Mock streaming RAG for UI testing without LLM dependencies.
        Keeps latency between steps to mimic real execution timing.
        """

        ques = data.query
        flag = data.flag

        # ----------------------------
        # Step 1: Pretend we built docs
        # ----------------------------
        time.sleep(2)
        yield self._stream_event(
            "retrieved_parents",
            {"count": 3},
        )

        # ----------------------------
        # Step 2: Stream fake LLM answer
        # ----------------------------
        time.sleep(2)
        fake_answer = (
            "The Lyapunov exponent measures how sensitive a dynamical system "
            "is to initial conditions. A positive exponent indicates chaos."
        )

        yield self._stream_event(
            "llm_response",
            {
                "text": fake_answer,
                "model": "mock-llm",
            },
        )

        # ----------------------------
        # Step 3: Fake structured output
        # ----------------------------
        time.sleep(2)

        if flag == "history":
            fake_format = {
                "date": "2025-07-01",
                "url": "https://math.libretexts.org/Lyapunov_Exponent",
            }
        else:
            fake_format = {
                "url": "https://math.libretexts.org/Lyapunov_Exponent",
            }

        yield self._stream_event(
            "output_parser",
            {"format": fake_format},
        )

        # ----------------------------
        # Step 4: Fake post processing
        # ----------------------------
        time.sleep(2)

        fake_docs = [
            {
                "content": "9.3: Lyapunov Exponent - Mathematics LibreTexts",
                "metadata": {
                    "source": "https://math.libretexts.org/Bookshelves/Scientific_Computing_Simulations_and_Modeling/Introduction_to_the_Modeling_and_Analysis_of_Complex_Systems_(Sayama)/09%3A_Chaos/9.03%3A_Lyapunov_Exponent",
                    "date": None,
                    "title": "",
                    "type": flag,
                },
            },
        ]

        yield self._stream_event(
            "post_processing",
            {"validated_docs": len(fake_docs)},
        )
        time.sleep(2)
        # ----------------------------
        # Step 5: Final response
        # ----------------------------
        res = SearchResponse(
            success=True,
            result=fake_answer,
            format=fake_format,
            model="mock-llm",
            docs=fake_docs,
        )

        yield self._stream_event(
            "final",
            res.model_dump(),
        )


class Retrieval:
    """Factory for providing a CoreRetrieval instance to FastAPI."""

    @staticmethod
    def get_retrieval_service() -> CoreRetrieval:
        """Create a new CoreRetrieval instance for request handling.
        Keeps dependency injection explicit and testable.
        Separates construction from API controller code.
        """
        return CoreRetrieval()
