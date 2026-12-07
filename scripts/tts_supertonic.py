"""병원비패스 2.1.0 시연 영상용 오픈소스 한국어 TTS 합성기 (Supertone/supertonic).

GitHub 오픈소스 프로젝트 `supertone-inc/supertonic` (`supertonic-3` ONNX 로컬 모델)을
사용해 CPU 환경에서도 자연스러운 한국어 구어체 내레이션 WAV를 일괄 생성합니다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import supertonic


def trim_and_normalize(
    wav: np.ndarray,
    sample_rate: int,
    threshold: float = 0.008,
    head_ms: int = 60,
    tail_ms: int = 120,
    target_peak: float = 0.84,
) -> np.ndarray:
    """앞뒤 불필요한 무음을 부드럽게 정리하고 피크 음량을 균일화합니다."""
    mono = np.squeeze(wav).astype(np.float32)
    if mono.ndim != 1 or mono.size == 0:
        return wav

    active = np.flatnonzero(np.abs(mono) >= threshold)
    if active.size > 0:
        head = int(sample_rate * head_ms / 1000)
        tail = int(sample_rate * tail_ms / 1000)
        start = max(0, int(active[0]) - head)
        end = min(mono.size, int(active[-1]) + 1 + tail)
        mono = mono[start:end]

    peak = float(np.max(np.abs(mono))) if mono.size else 0.0
    if peak > 1e-6:
        gain = min(target_peak / peak, 3.0)
        mono = np.clip(mono * gain, -0.98, 0.98)

    return mono.reshape(1, -1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Supertone Supertonic 한국어 배치 TTS 합성기")
    parser.add_argument("--manifest", required=True, help="합성 대상 JSON 매니페스트 경로")
    parser.add_argument("--voice", default="F1", help="Supertonic 화자 프리셋 (F1~F5, M1~M5)")
    parser.add_argument("--speed", type=float, default=1.06, help="발화 속도 배율 (기본 1.06)")
    parser.add_argument("--steps", type=int, default=10, help="디퓨전 추론 스텝 수 (기본 10)")
    parser.add_argument("--silence", type=float, default=0.22, help="문장 간 쉼표 간격 초 (기본 0.22)")
    args = parser.parse_args()

    manifest_path = Path(args.manifest)
    items = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if not isinstance(items, list) or not items:
        print("ERROR: manifest must be a non-empty JSON list", file=sys.stderr)
        return 1

    tts = supertonic.TTS(auto_download=True)
    style = tts.get_voice_style(args.voice)

    results: list[dict[str, object]] = []
    for item in items:
        beat_id = int(item["id"])
        text = str(item["text"]).strip()
        out_path = Path(str(item["wav"]))
        out_path.parent.mkdir(parents=True, exist_ok=True)

        wav, _dur = tts.synthesize(
            text,
            voice_style=style,
            total_steps=args.steps,
            speed=args.speed,
            silence_duration=args.silence,
            lang="ko",
        )
        cleaned = trim_and_normalize(wav, tts.sample_rate)
        tts.save_audio(cleaned, str(out_path))
        actual_sec = float(cleaned.shape[-1]) / float(tts.sample_rate)
        results.append({"id": beat_id, "wav": str(out_path), "duration": round(actual_sec, 3)})
        print(f"  [TTS {beat_id:02d}] {actual_sec:5.2f}s -> {out_path.name}", flush=True)

    summary_path = manifest_path.with_suffix(".out.json")
    summary_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
