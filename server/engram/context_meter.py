from __future__ import annotations

import math

from .models import ContextStats, ProviderProfile, SavingsConfidence, TokenEstimationSource


_PROFILE_CHARS_PER_TOKEN = {
    ProviderProfile.CLAUDE: 3.8,
    ProviderProfile.CODEX: 4.0,
    ProviderProfile.CLINE: 3.8,
    ProviderProfile.OPENCODE: 4.0,
    ProviderProfile.OPENAI: 4.0,
    ProviderProfile.GENERIC: 4.0,
}


class ContextMeter:
    def estimate_tokens(self, text: str, provider_profile: ProviderProfile = ProviderProfile.GENERIC) -> tuple[int, TokenEstimationSource]:
        profile = provider_profile if provider_profile in _PROFILE_CHARS_PER_TOKEN else ProviderProfile.GENERIC
        chars_per_token = _PROFILE_CHARS_PER_TOKEN.get(profile, _PROFILE_CHARS_PER_TOKEN[ProviderProfile.GENERIC])
        source = TokenEstimationSource.PROFILE_ESTIMATE if profile != ProviderProfile.GENERIC else TokenEstimationSource.CHAR_FALLBACK
        return max(1, math.ceil(len(text) / chars_per_token)), source

    def stats(
        self,
        packet: str,
        budget_tokens: int,
        provider_profile: ProviderProfile = ProviderProfile.GENERIC,
        selected_memory_count: int = 0,
        candidate_count: int = 0,
        baseline_text: str | None = None,
        baseline_tokens: int | None = None,
        selected_lesson_count: int = 0,
    ) -> ContextStats:
        packet_tokens, source = self.estimate_tokens(packet, provider_profile)
        baseline_estimate: int | None = None
        savings_percent: float | None = None
        confidence = SavingsConfidence.UNAVAILABLE
        if baseline_tokens is not None:
            baseline_estimate = max(1, baseline_tokens)
            confidence = SavingsConfidence.MEASURED
        elif baseline_text:
            baseline_estimate, _ = self.estimate_tokens(baseline_text, provider_profile)
            confidence = SavingsConfidence.ESTIMATED
        if baseline_estimate is not None:
            savings_percent = round(max(0.0, 1.0 - (packet_tokens / baseline_estimate)) * 100.0, 2)
        return ContextStats(
            provider_profile=provider_profile,
            packet_chars=len(packet),
            packet_bytes=len(packet.encode("utf-8")),
            packet_tokens_estimated=packet_tokens,
            budget_tokens=budget_tokens,
            baseline_tokens_estimated=baseline_estimate,
            estimated_context_savings_percent=savings_percent,
            token_estimation_source=source,
            savings_confidence=confidence,
            selected_memory_count=selected_memory_count,
            dropped_low_roi_count=max(0, candidate_count - selected_memory_count),
            # A lessons-only packet is real recall, not an abstention.
            abstained=selected_memory_count == 0 and selected_lesson_count == 0,
            selected_lesson_count=selected_lesson_count,
        )
