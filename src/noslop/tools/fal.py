"""fal generation tools (SPEC §6.3).

Assets are cached by a hash of (endpoint, arguments), so a revision only
regenerates what changed. Every call is recorded on the given trace step.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path

import fal_client
import httpx

from noslop.tracer import Step


@dataclass
class Asset:
    path: str
    url: str          # fal CDN URL, reusable as a reference / image_url input
    kind: str         # image | video | audio
    endpoint: str
    seed: int | None
    ms: int
    cached: bool


class FalTools:
    def __init__(self, cfg: dict, assets_dir: Path):
        self.cfg = cfg
        self.dir = Path(assets_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._sem = asyncio.Semaphore(cfg.get("concurrency", 4))

    async def _call(self, kind: str, endpoint: str, args: dict, name: str,
                    step: Step | None) -> Asset:
        key = hashlib.sha1(json.dumps([endpoint, args], sort_keys=True).encode()).hexdigest()[:12]
        meta_path = self.dir / f"{name}-{key}.json"
        if meta_path.exists():
            asset = Asset(**json.loads(meta_path.read_text(encoding="utf-8")) | {"cached": True})
            if step:
                step.tool_call(f"fal:{endpoint}", args, {"path": asset.path, "cached": True}, 0)
            return asset

        t0 = time.perf_counter()
        async with self._sem:
            try:
                result = await fal_client.subscribe_async(endpoint, arguments=args,
                                                          client_timeout=600)
            except Exception as e:
                ms = int((time.perf_counter() - t0) * 1000)
                if step:
                    step.tool_call(f"fal:{endpoint}", args, None, ms, f"{type(e).__name__}: {e}")
                raise
        url = (result.get(kind) or {}).get("url") if kind in ("video", "audio") else \
            (result.get("images") or [{}])[0].get("url")
        if not url:
            raise RuntimeError(f"{endpoint} returned no {kind}: {str(result)[:200]}")
        ext = url.split("?")[0].rsplit(".", 1)[-1][:4] or {"image": "png", "video": "mp4"}[kind]
        path = self.dir / f"{name}-{key}.{ext}"
        async with httpx.AsyncClient(timeout=120, follow_redirects=True) as http:
            r = await http.get(url)
            r.raise_for_status()
            path.write_bytes(r.content)
        ms = int((time.perf_counter() - t0) * 1000)
        asset = Asset(path=str(path), url=url, kind=kind, endpoint=endpoint,
                      seed=args.get("seed"), ms=ms, cached=False)
        meta_path.write_text(json.dumps(asset.__dict__ | {"cached": False}), encoding="utf-8")
        if step:
            step.tool_call(f"fal:{endpoint}", args,
                           {"path": str(path), "url": url, "timings": result.get("timings"),
                            "expanded_prompt": result.get("expanded_prompt")}, ms)
        return asset

    async def _as_url(self, ref: str) -> str:
        return ref if ref.startswith(("http://", "https://", "data:")) else \
            await fal_client.upload_file_async(Path(ref))

    async def generate_image(self, prompt: str, name: str, refs: list[str] = (),
                             seed: int | None = None, step: Step | None = None) -> Asset:
        """9:16 still. `refs` (URLs or local paths) keep people/products consistent."""
        args: dict = {"prompt": prompt, "aspect_ratio": "9:16", "resolution": "1K",
                      "num_images": 1, "output_format": "png"}
        if seed is not None:
            args["seed"] = seed
        if refs:
            args["context"] = [{"type": "image", "image_url": await self._as_url(r)} for r in refs]
        return await self._call("image", self.cfg["image"], args, name, step)

    async def reference_to_video(self, prompt: str, refs: list[str], name: str,
                                 duration: float = 4, seed: int | None = None,
                                 fast: bool = False, step: Step | None = None) -> Asset:
        """MiniMax H3 reference-to-video: refs are 'Image 1', 'Image 2'… in the prompt."""
        args: dict = {"prompt": prompt,
                      "reference_image_urls": [await self._as_url(r) for r in refs],
                      "aspect_ratio": "9:16", "duration": duration,
                      "resolution": self.cfg["video_resolution"],
                      "prompt_expansion_mode": self.cfg.get("prompt_expansion", "disabled")}
        if seed is not None:
            args["seed"] = seed
        endpoint = self.cfg["video_ref_fast" if fast else "video_ref"]
        return await self._call("video", endpoint, args, name, step)

    async def music(self, prompt: str, duration: float, name: str = "music",
                    step: Step | None = None) -> Asset:
        args = {"prompt": prompt, "duration": round(duration, 1), "output_format": "mp3"}
        return await self._call("audio", self.cfg["music"], args, name, step)

    async def speech(self, text: str, name: str, step: Step | None = None) -> Asset:
        args = {"text": text, "output_format": "url"}
        return await self._call("audio", self.cfg["tts"], args, name, step)

    async def image_to_video(self, image: str, motion_prompt: str, name: str,
                             duration: float = 5, seed: int | None = None,
                             step: Step | None = None) -> Asset:
        """MiniMax image-to-video at the configured resolution; keeps the image's shape."""
        args: dict = {"prompt": motion_prompt, "image_url": await self._as_url(image),
                      "duration": duration, "resolution": self.cfg["video_resolution"],
                      "prompt_expansion_mode": "balanced"}
        if seed is not None:
            args["seed"] = seed
        return await self._call("video", self.cfg["video_i2v"], args, name, step)
