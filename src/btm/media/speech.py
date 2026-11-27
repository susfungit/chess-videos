"""Synthesize narration clips from commentary beats (clause-level)."""
from __future__ import annotations

from pathlib import Path

from btm.config import ProductionConfig
from btm.media.pronounce import expand_for_speech, load_name_dictionary
from btm.models import GameDoc
from btm.models.content_docs import CommentaryDoc
from btm.models.media_docs import AudioDoc, Clip
from btm.providers.tts import get_tts_provider
from btm.providers.tts.base import synthesize_cached


def synthesize_commentary(
    commentary: CommentaryDoc,
    game: GameDoc,
    config: ProductionConfig,
    run_dir: Path,
    cache_dir: Path,
    names_path: Path | None = None,
    progress=None,
) -> AudioDoc:
    names = load_name_dictionary(names_path)
    # One provider per distinct voice so dual commentary caches independently.
    providers: dict[str, object] = {}

    def provider_for(speaker: str):
        voice = config.tts.voice_for(speaker)
        if voice not in providers:
            cfg = config.tts.model_copy(deep=True)
            cfg.voice = voice
            providers[voice] = get_tts_provider(cfg)
        return providers[voice]
    narration_dir = run_dir / "audio" / "narration"
    narration_dir.mkdir(parents=True, exist_ok=True)

    clips: list[Clip] = []
    speakable = [
        (beat, idx, clause)
        for beat in commentary.beats
        for idx, clause in enumerate(beat.clauses)
        if clause.text.strip()
    ]
    for n, (beat, idx, clause) in enumerate(speakable):
        spoken = expand_for_speech(clause.text, names)
        cached_path, n_samples = synthesize_cached(provider_for(beat.speaker), spoken, cache_dir)
        clip_id = f"{beat.beat_id}_c{idx}"
        local = narration_dir / f"{clip_id}.wav"
        if not local.exists() or local.stat().st_size != cached_path.stat().st_size:
            local.write_bytes(cached_path.read_bytes())
        clips.append(
            Clip(clip_id=clip_id, beat_id=beat.beat_id, clause_index=idx,
                 text=clause.text, spoken_text=spoken,
                 path=str(local.relative_to(run_dir)), n_samples=n_samples)
        )
        if progress:
            progress(f"tts: clip {n + 1}/{len(speakable)}")
    return AudioDoc(game_id=game.game_id, voice=config.tts.voice,
                    provider=config.tts.provider, clips=clips)
