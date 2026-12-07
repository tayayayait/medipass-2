"""병원비패스 2.1.0 고화질(Lanczos3 + UnsharpMask + CAS + CRF 13) 실제 시연 영상 렌더러.

기존 GDI+ Bicubic/CRF 19 대비 한국어 UI 텍스트 가독성을 극대화하기 위해:
1. Pillow LANCZOS3 리샘플링 + 텍스트 전용 미세 UnsharpMask 적용
2. FFmpeg stdin 직접 파이프 (임시 RAW 파일 0바이트) + AMD CAS 샤프닝 + x264 CRF 13(-tune stillimage)
3. 정적 구간 프레임 캐시로 1920x1080 24fps 고속 렌더링
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1920, 1080
STAGE_X, STAGE_Y, STAGE_W, STAGE_H = 40, 74, 1840, 866
BG_MATTE = (14, 28, 31)
TOP_TITLE_COLOR = (244, 248, 249)
TOP_TAG_COLOR = (147, 230, 198)
SUBTITLE_COLOR = (242, 246, 247)
STAGE_BORDER = (36, 58, 63)

FONT_BOLD = ImageFont.truetype(r"C:\Windows\Fonts\malgunbd.ttf", 21)
FONT_TAG = ImageFont.truetype(r"C:\Windows\Fonts\malgunbd.ttf", 19)
FONT_SUB = ImageFont.truetype(r"C:\Windows\Fonts\malgun.ttf", 27)


def smooth_step(t: float) -> float:
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return t * t * (3.0 - 2.0 * t)


def lerp_rect(a: tuple[float, float, float, float], b: tuple[float, float, float, float], t: float) -> tuple[float, float, float, float]:
    u = smooth_step(t)
    return (
        a[0] + (b[0] - a[0]) * u,
        a[1] + (b[1] - a[1]) * u,
        a[2] + (b[2] - a[2]) * u,
        a[3] + (b[3] - a[3]) * u,
    )


def probe_duration(path: str) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        text=True,
    )
    return float(out.strip())


def crop_and_fit_stage(src: Image.Image, crop: tuple[float, float, float, float]) -> Image.Image:
    """소스 스크린샷의 지정 영역을 Lanczos3 + 미세 샤프닝으로 1840x866 스테이지에 맞춤."""
    cx, cy, cw, ch = crop
    x0 = max(0, int(round(cx)))
    y0 = max(0, int(round(cy)))
    x1 = min(src.width, int(round(cx + cw)))
    y1 = min(src.height, int(round(cy + ch)))
    region = src.crop((x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)))

    scale = min(STAGE_W / region.width, STAGE_H / region.height)
    dst_w = max(1, int(round(region.width * scale)))
    dst_h = max(1, int(round(region.height * scale)))

    resized = region.resize((dst_w, dst_h), Image.Resampling.LANCZOS)
    if scale > 1.05:
        # UI 텍스트 획을 또렷하게 살리되 과도한 링잉 방지
        pct = 95 if scale < 2.2 else 120
        resized = resized.filter(ImageFilter.UnsharpMask(radius=0.85, percent=pct, threshold=2))

    stage = Image.new("RGB", (STAGE_W, STAGE_H), (255, 255, 255))
    ox = (STAGE_W - dst_w) // 2
    oy = (STAGE_H - dst_h) // 2
    stage.paste(resized, (ox, oy))
    return stage


def draw_cursor(canvas: Image.Image, x: float, y: float, click_pulse: float) -> None:
    """부드러운 빨간 클릭 헤일로 + 선명한 화살표 커서를 합성."""
    radius = int(round(26.0 + 22.0 * click_pulse))
    alpha_max = min(255, int(round(95.0 + 115.0 * click_pulse)))
    size = radius * 2 + 2
    yy, xx = np.ogrid[-radius : radius + 2, -radius : radius + 2]
    dist = np.sqrt(xx * xx + yy * yy) / max(1.0, float(radius))
    falloff = np.clip(1.0 - dist, 0.0, 1.0) ** 1.6
    halo_arr = np.zeros((size, size, 4), dtype=np.uint8)
    halo_arr[..., 0] = 239
    halo_arr[..., 1] = 68
    halo_arr[..., 2] = 68
    halo_arr[..., 3] = (falloff * alpha_max).astype(np.uint8)
    halo_img = Image.fromarray(halo_arr, mode="RGBA")
    canvas.paste(halo_img, (int(round(x)) - radius, int(round(y)) - radius), halo_img)

    draw = ImageDraw.Draw(canvas)
    arrow = [
        (x, y),
        (x, y + 34.0),
        (x + 9.0, y + 26.0),
        (x + 16.0, y + 39.0),
        (x + 22.0, y + 36.0),
        (x + 15.0, y + 23.0),
        (x + 26.0, y + 23.0),
    ]
    # 흰 외곽선 후 진한 남색 채우기
    for dx, dy in [(-2, 0), (2, 0), (0, -2), (0, 2), (-1, -1), (1, 1), (-1, 1), (1, -1)]:
        draw.polygon([(px + dx, py + dy) for px, py in arrow], fill=(255, 255, 255))
    draw.polygon(arrow, fill=(15, 23, 42))


def make_chrome_layer(top_left: str, top_right: str, subtitle: str) -> Image.Image:
    """상단 타이틀 바 + 하단 1줄 자막 배경 캔버스를 1회 렌더링해 재사용."""
    base = Image.new("RGB", (W, H), BG_MATTE)
    draw = ImageDraw.Draw(base)
    draw.text((40, 22), top_left, font=FONT_BOLD, fill=TOP_TITLE_COLOR)
    bbox_r = draw.textbbox((0, 0), top_right, font=FONT_TAG)
    tw_r = bbox_r[2] - bbox_r[0]
    draw.text((W - 40 - tw_r, 24), top_right, font=FONT_TAG, fill=TOP_TAG_COLOR)

    if subtitle.strip():
        bbox_s = draw.textbbox((0, 0), subtitle, font=FONT_SUB)
        sw = bbox_s[2] - bbox_s[0]
        sh = bbox_s[3] - bbox_s[1]
        sx = (W - sw) / 2.0
        sy = 950.0 + (118.0 - sh) / 2.0 - bbox_s[1]
        draw.text((sx, sy), subtitle, font=FONT_SUB, fill=SUBTITLE_COLOR)

    draw.rectangle(
        [STAGE_X - 1, STAGE_Y - 1, STAGE_X + STAGE_W, STAGE_Y + STAGE_H],
        outline=STAGE_BORDER,
        width=2,
    )
    return base


def render_segment(seg: dict[str, object], build_dir: Path, fps: int = 24, crf: int = 13) -> Path:
    seg_id = int(seg["id"])
    wav_path = str(seg["wav"])
    handle_sec = float(seg.get("handle_sec", 0.45))
    seg_dur = probe_duration(wav_path) + handle_sec
    total_frames = max(1, int(round(seg_dur * fps)))

    top_left = str(seg["top_left"])
    top_right = str(seg["top_right"])
    subtitles = [str(s) for s in seg["subtitles"]]
    sub_ends = [float(x) for x in seg["sub_ends"]]
    show_cursor = bool(seg["show_cursor"])
    crossfade_sec = float(seg["crossfade_sec"])
    steps: list[dict[str, object]] = list(seg["steps"])

    print(f"  [BEAT {seg_id:02d}] {top_right} ({seg_dur:.2f}s, {total_frames}f)", flush=True)

    # 소스 이미지 로드 (1회) 및 정적 스테이지 캐시
    src_cache: dict[str, Image.Image] = {}
    stage_cache: dict[tuple[str, tuple[float, float, float, float]], Image.Image] = {}
    for st in steps:
        p = str(st["img"])
        if p not in src_cache:
            src_cache[p] = Image.open(p).convert("RGB")
        crop_t = tuple(float(v) for v in st["crop"])
        key = (p, crop_t)
        if key not in stage_cache:
            stage_cache[key] = crop_and_fit_stage(src_cache[p], crop_t)

    chrome_cache = [make_chrome_layer(top_left, top_right, s) for s in subtitles]

    mp4_path = build_dir / f"beat_{seg_id:02d}.mp4"
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{W}x{H}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-i",
        wav_path,
        "-vf",
        "cas=0.32,format=yuv420p",
        "-af",
        f"aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={seg_dur:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        str(crf),
        "-profile:v",
        "high",
        "-tune",
        "stillimage",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        str(mp4_path),
    ]

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None

    last_static_key: tuple[object, ...] | None = None
    last_raw_bytes: bytes | None = None

    try:
        for f in range(total_frames):
            frac = (f / (total_frames - 1)) if total_frames > 1 else 0.0
            cur_sec = f / fps

            idx = 0
            while idx < len(steps) - 1 and frac > float(steps[idx]["end"]):
                idx += 1

            step_start_sec = 0.0 if idx == 0 else float(steps[idx - 1]["end"]) * seg_dur
            step_end_sec = float(steps[idx]["end"]) * seg_dur
            step_dur = max(0.05, step_end_sec - step_start_sec)
            local_t = (cur_sec - step_start_sec) / step_dur

            s_idx = 0
            while s_idx < len(sub_ends) - 1 and frac > sub_ends[s_idx]:
                s_idx += 1

            # 커서 위치 계산
            cx = cy = 0.5
            pulse = 0.0
            if show_cursor:
                prev_idx = max(0, idx - 1)
                ct = smooth_step(min(1.0, local_t * 1.4))
                cx = float(steps[prev_idx]["cx"]) + (float(steps[idx]["cx"]) - float(steps[prev_idx]["cx"])) * ct
                cy = float(steps[prev_idx]["cy"]) + (float(steps[idx]["cy"]) - float(steps[prev_idx]["cy"])) * ct
                clk = float(steps[idx]["clk"])
                if clk > 0.01:
                    pulse = clk * math.sin(math.pi * min(1.0, max(0.0, local_t)))

            elapsed_in_step = cur_sec - step_start_sec
            in_transition = idx > 0 and crossfade_sec > 0.01 and elapsed_in_step < crossfade_sec

            # 정적 프레임 캐시 히트 체크 (전환 끝 + 커서 정지 + 클릭 없음)
            static_key: tuple[object, ...] | None = None
            if not in_transition and pulse < 0.005:
                static_key = (idx, s_idx, show_cursor, round(cx, 4), round(cy, 4))
                if static_key == last_static_key and last_raw_bytes is not None:
                    proc.stdin.write(last_raw_bytes)
                    continue

            cur_img_p = str(steps[idx]["img"])
            cur_crop = tuple(float(v) for v in steps[idx]["crop"])

            if in_transition:
                tr = elapsed_in_step / crossfade_sec
                prev_img_p = str(steps[idx - 1]["img"])
                prev_crop = tuple(float(v) for v in steps[idx - 1]["crop"])
                if cur_img_p == prev_img_p:
                    # 동일 이미지: 부드러운 카메라 팬/줌
                    interp_crop = lerp_rect(prev_crop, cur_crop, tr)
                    stage_img = crop_and_fit_stage(src_cache[cur_img_p], interp_crop)
                else:
                    stage_a = stage_cache[(prev_img_p, prev_crop)]
                    stage_b = stage_cache[(cur_img_p, cur_crop)]
                    stage_img = Image.blend(stage_a, stage_b, smooth_step(tr))
            else:
                stage_img = stage_cache[(cur_img_p, cur_crop)]

            frame = chrome_cache[s_idx].copy()
            frame.paste(stage_img, (STAGE_X, STAGE_Y))
            if show_cursor:
                draw_cursor(frame, STAGE_X + STAGE_W * cx, STAGE_Y + STAGE_H * cy, pulse)

            raw = frame.tobytes()
            proc.stdin.write(raw)
            if static_key is not None:
                last_static_key = static_key
                last_raw_bytes = raw
            else:
                last_static_key = None
                last_raw_bytes = None
    finally:
        proc.stdin.close()

    rc = proc.wait()
    if rc != 0 or not mp4_path.exists():
        raise RuntimeError(f"FFmpeg failed for beat {seg_id} (exit={rc})")
    return mp4_path


def main() -> int:
    parser = argparse.ArgumentParser(description="고화질 Lanczos3+CAS+CRF13 실제 빌더 시연 렌더러")
    parser.add_argument("--plan", required=True, help="세그먼트 구성 JSON 경로")
    parser.add_argument("--build-dir", required=True, help="임시 세그먼트 출력 폴더")
    parser.add_argument("--out-main", required=True, help="최종 메인 MP4 경로")
    parser.add_argument("--out-copy", default="", help="복사본 MP4 경로 (선택)")
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--crf", type=int, default=13)
    args = parser.parse_args()

    plan_path = Path(args.plan)
    build_dir = Path(args.build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)
    segments = json.loads(plan_path.read_text(encoding="utf-8-sig"))

    seg_files: list[Path] = []
    for seg in segments:
        seg_files.append(render_segment(seg, build_dir, fps=args.fps, crf=args.crf))

    concat_path = build_dir / "concat_hd.txt"
    concat_lines = [f"file '{p.as_posix()}'" for p in seg_files]
    concat_path.write_text("\n".join(concat_lines) + "\n", encoding="ascii")

    out_main = Path(args.out_main)
    out_main.parent.mkdir(parents=True, exist_ok=True)
    rc = subprocess.call(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_path),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(out_main),
        ]
    )
    if rc != 0 or not out_main.exists():
        print(f"ERROR: final concat failed (exit={rc})", file=sys.stderr)
        return 1

    if args.out_copy:
        out_copy = Path(args.out_copy)
        out_copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_main, out_copy)

    print("\n=== 고화질 1080p 렌더링 완료 ===", flush=True)
    subprocess.call(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels,bit_rate",
            "-show_entries",
            "format=duration,size,bit_rate",
            "-of",
            "default=noprint_wrappers=1",
            str(out_main),
        ]
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
