from __future__ import annotations

import re

from .models import LinkType, MemoryCandidate, MemoryType, WorkEventKind


ENTITY_RE = re.compile(r"\b[A-Z][A-Za-z0-9_-]{2,}\b")
QUESTION_RE = re.compile(r"\b(todo|follow up|next|later|need to|should|open)\b", re.I)


class SensoryWorker:
    def analyze(self, content: str) -> dict[str, object]:
        entities = sorted(set(ENTITY_RE.findall(content)))
        return {
            "entities": entities,
            "importance_hint": self._importance(content),
            "has_open_loop": bool(QUESTION_RE.search(content) or "?" in content),
        }

    def _importance(self, content: str) -> float:
        lowered = content.lower()
        if any(word in lowered for word in ["important", "remember", "decision", "never", "always"]):
            return 0.9
        if any(word in lowered for word in ["prefer", "todo", "bug", "error", "failed"]):
            return 0.75
        return 0.5


class MemoryExtractionWorker:
    def extract(self, content: str, sensory: dict[str, object]) -> list[MemoryCandidate]:
        lowered = content.lower()
        importance = float(sensory["importance_hint"])
        candidates = [
            MemoryCandidate(
                type=MemoryType.EPISODE,
                content=content,
                confidence=0.95,
                importance=max(0.45, importance),
                metadata={"sensory": sensory},
            )
        ]

        if "prefer" in lowered or "preference" in lowered:
            candidates.append(
                MemoryCandidate(
                    type=MemoryType.PREFERENCE,
                    content=self._sentence_with(content, ["prefer", "preference"]) or content,
                    confidence=0.78,
                    importance=max(importance, 0.75),
                )
            )
        decision_sentence = self._decision_sentence(content)
        if decision_sentence:
            candidates.append(
                MemoryCandidate(
                    type=MemoryType.DECISION,
                    content=decision_sentence,
                    confidence=0.82,
                    importance=max(importance, 0.8),
                )
            )
        if any(word in lowered for word in ["error", "failed", "bug", "regression"]):
            candidates.append(
                MemoryCandidate(
                    type=MemoryType.ERROR,
                    content=self._sentence_with(content, ["error", "failed", "bug", "regression"]) or content,
                    confidence=0.8,
                    importance=max(importance, 0.8),
                )
            )
        if any(word in lowered for word in ["how to", "workflow", "procedure", "command", "pattern"]):
            candidates.append(
                MemoryCandidate(
                    type=MemoryType.SKILL,
                    content=self._sentence_with(content, ["how to", "workflow", "procedure", "command", "pattern"]) or content,
                    confidence=0.72,
                    importance=max(importance, 0.65),
                )
            )
        if sensory["has_open_loop"]:
            candidates.append(
                MemoryCandidate(
                    type=MemoryType.OPEN_LOOP,
                    content=self._sentence_with(content, ["todo", "follow up", "next", "need to", "should"]) or content,
                    confidence=0.7,
                    importance=max(importance, 0.7),
                )
            )
        for entity in sensory["entities"]:
            candidates.append(
                MemoryCandidate(
                    type=MemoryType.ENTITY,
                    content=str(entity),
                    confidence=0.65,
                    importance=0.4,
                    metadata={"name": entity},
                )
            )
        return candidates

    def _sentence_with(self, content: str, needles: list[str]) -> str | None:
        for sentence in re.split(r"(?<=[.!?])\s+", content):
            lowered = sentence.lower()
            if any(needle in lowered for needle in needles):
                return sentence.strip()
        return None

    def _decision_sentence(self, content: str) -> str | None:
        engineering_verbs = {
            "adopt",
            "call",
            "choose",
            "configure",
            "implement",
            "keep",
            "persist",
            "remove",
            "require",
            "store",
            "switch",
            "use",
        }
        for sentence in re.split(r"(?<=[.!?])\s+", content):
            lowered = sentence.lower()
            if "decision" in lowered:
                return sentence.strip()
            if "decided" not in lowered:
                continue
            tokens = re.findall(r"[a-z0-9_]+", lowered)
            if len(tokens) >= 4 and any(token in engineering_verbs for token in tokens):
                return sentence.strip()
        return None


class EngineeringExtractionWorker:
    def extract(
        self,
        kind: WorkEventKind,
        content: str,
        files: list[str],
        symbols: list[str],
        commands: list[str],
        tests: list[str],
    ) -> list[MemoryCandidate]:
        metadata = {
            "work_kind": kind.value,
            "files": files,
            "symbols": symbols,
            "commands": commands,
            "tests": tests,
        }
        candidates = [
            MemoryCandidate(
                type=MemoryType.EPISODE,
                content=f"{kind.value}: {content}",
                confidence=0.92,
                importance=0.65,
                metadata=metadata,
            )
        ]

        if kind == WorkEventKind.DECISION_MADE:
            candidates.append(self._candidate(MemoryType.DECISION, content, 0.88, 0.9, metadata))
        elif kind == WorkEventKind.APPROACH_REJECTED:
            candidates.append(self._candidate(MemoryType.REJECTED_APPROACH, content, 0.86, 0.88, metadata))
            candidates.append(self._candidate(MemoryType.WARNING, f"Do not repeat rejected approach: {content}", 0.82, 0.9, metadata))
        elif kind == WorkEventKind.TEST_FAILED:
            candidates.append(self._candidate(MemoryType.ERROR, content, 0.88, 0.92, metadata))
            candidates.append(self._candidate(MemoryType.WARNING, f"Prior failure: {content}", 0.84, 0.92, metadata))
        elif kind == WorkEventKind.TEST_PASSED:
            candidates.append(self._candidate(MemoryType.TEST, content, 0.82, 0.72, metadata))
        elif kind == WorkEventKind.COMMAND_RUN:
            for command in commands or [content]:
                candidates.append(self._candidate(MemoryType.COMMAND, command, 0.76, 0.62, metadata))
        elif kind == WorkEventKind.USER_CORRECTION:
            candidates.append(self._candidate(MemoryType.USER_CORRECTION, content, 0.94, 0.96, metadata))
            candidates.append(self._candidate(MemoryType.WARNING, f"User correction to honor: {content}", 0.9, 0.95, metadata))
        elif kind == WorkEventKind.TASK_COMPLETED:
            candidates.append(self._candidate(MemoryType.FIX, content, 0.82, 0.78, metadata))
        elif kind == WorkEventKind.PLAN_PROPOSED:
            candidates.append(self._candidate(MemoryType.OPEN_LOOP, content, 0.7, 0.65, metadata))

        for file_path in files:
            candidates.append(self._candidate(MemoryType.FILE, file_path, 0.7, 0.55, metadata | {"path": file_path}))
        for symbol in symbols:
            candidates.append(self._candidate(MemoryType.ENTITY, symbol, 0.68, 0.45, metadata | {"symbol": symbol}))
        for test in tests:
            candidates.append(self._candidate(MemoryType.TEST, test, 0.72, 0.62, metadata | {"test": test}))
        return candidates

    def _candidate(
        self,
        memory_type: MemoryType,
        content: str,
        confidence: float,
        importance: float,
        metadata: dict[str, object],
    ) -> MemoryCandidate:
        return MemoryCandidate(
            type=memory_type,
            content=content,
            confidence=confidence,
            importance=importance,
            metadata=dict(metadata),
        )


class LinkInferenceWorker:
    def infer_link_type(self, source: str, target: str) -> LinkType | None:
        source_l = source.lower()
        target_l = target.lower()
        if source_l == target_l:
            return LinkType.SAME_ENTITY
        overlap = self._overlap(source_l, target_l)
        if self._has_update_intent(source_l) and overlap >= 3:
            return LinkType.UPDATES
        if any(word in source_l for word in ["not", "wrong", "contradict", "no longer"]) and overlap >= 3:
            return LinkType.CONTRADICTS
        if overlap >= 2:
            return LinkType.SIMILAR_TO
        return None

    def _has_update_intent(self, content: str) -> bool:
        return bool(
            re.search(r"\b(update|updated|changed|replaced|replace)\b", content)
            or "instead of" in content
            or "no longer" in content
        )

    def _overlap(self, left: str, right: str) -> int:
        left_words = {word for word in re.findall(r"[a-z0-9_]+", left) if len(word) > 3}
        right_words = {word for word in re.findall(r"[a-z0-9_]+", right) if len(word) > 3}
        return len(left_words & right_words)
