"""Metadata inspection & removal core for NovelAI (and general) images.

Handles:
  * PNG text chunks (tEXt / iTXt / zTXt), eXIf, iCCP, tIME etc.
  * NovelAI "stealth" metadata hidden in the alpha-channel LSB
    (stealth_pngcomp / stealth_pnginfo) and RGB-LSB variants
  * JPEG APPn / COM segments (lossless, no recompression)
  * WebP EXIF / XMP / ICCP RIFF chunks (lossless, no recompression)
"""
from __future__ import annotations

import gzip
import io
import json
import os
import struct
import uuid
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from PIL import Image, PngImagePlugin

SUPPORTED_EXT = {".png", ".jpg", ".jpeg", ".webp"}
STEALTH_MAGICS = {
    b"stealth_pnginfo": ("alpha", False),
    b"stealth_pngcomp": ("alpha", True),
    b"stealth_rgbinfo": ("rgb", False),
    b"stealth_rgbcomp": ("rgb", True),
}
PNG_SIG = b"\x89PNG\r\n\x1a\n"
# PNG chunks that never carry pixel data and are safe to drop.
PNG_META_CHUNKS = {b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"iCCP", b"tIME",
                   b"sRGB", b"gAMA", b"cHRM", b"pHYs", b"sBIT", b"caBX",
                   b"c2pa", b"dSIG"}
# Whitelist for output: everything else (text, private, unknown) is dropped.
PNG_KEEP_CHUNKS = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}


# --------------------------------------------------------------------------- #
#  Inspection
# --------------------------------------------------------------------------- #
@dataclass
class MetaReport:
    path: str
    fmt: str = ""
    width: int = 0
    height: int = 0
    size: int = 0
    entries: list = field(default_factory=list)   # [{key, value, kind}]
    stealth: Optional[dict] = None                # {mode, compressed, text}
    prompt: str = ""
    negative: str = ""
    seed: str = ""
    error: str = ""

    @property
    def has_meta(self) -> bool:
        return bool(self.entries or self.stealth)

    def to_dict(self):
        return {
            "path": self.path, "name": os.path.basename(self.path),
            "fmt": self.fmt, "width": self.width, "height": self.height,
            "size": self.size, "entries": self.entries,
            "stealth": self.stealth, "prompt": self.prompt,
            "negative": self.negative, "seed": self.seed, "has_meta": self.has_meta,
            "error": self.error,
        }


def _iter_png_chunks(data: bytes):
    pos = 8
    n = len(data)
    while pos + 8 <= n:
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + length
        yield ctype, data[pos + 8:pos + 8 + length], data[pos:end]
        pos = end
        if ctype == b"IEND":
            break


def _decode_png_text(ctype: bytes, body: bytes):
    try:
        if ctype == b"tEXt":
            k, v = body.split(b"\0", 1)
            return k.decode("latin-1"), v.decode("latin-1", "replace")
        if ctype == b"zTXt":
            k, rest = body.split(b"\0", 1)
            import zlib
            return k.decode("latin-1"), zlib.decompress(rest[1:]).decode("latin-1", "replace")
        if ctype == b"iTXt":
            k, rest = body.split(b"\0", 1)
            comp_flag, _method = rest[0], rest[1]
            rest = rest[2:]
            _lang, rest = rest.split(b"\0", 1)
            _tkey, text = rest.split(b"\0", 1)
            if comp_flag:
                import zlib
                text = zlib.decompress(text)
            return k.decode("latin-1"), text.decode("utf-8", "replace")
    except Exception:
        pass
    return ctype.decode(), f"<{len(body)} bytes>"


def _lsb_stream(img: Image.Image, mode: str) -> np.ndarray:
    """Return LSB bits in NovelAI read order (column-major)."""
    arr = np.asarray(img)
    if mode == "alpha":
        plane = arr[:, :, 3]
        return (plane.T.reshape(-1) & 1).astype(np.uint8)
    # rgb mode: per pixel R,G,B, column-major
    plane = arr[:, :, :3].transpose(1, 0, 2)
    return (plane.reshape(-1) & 1).astype(np.uint8)


def _bits_to_bytes(bits: np.ndarray) -> bytes:
    usable = len(bits) - len(bits) % 8
    return np.packbits(bits[:usable]).tobytes()


def read_stealth(img: Image.Image) -> Optional[dict]:
    if img.mode not in ("RGBA", "RGB", "LA", "P"):
        return None
    try:
        rgba = img.convert("RGBA") if img.mode != "RGBA" else img
    except Exception:
        return None
    modes = ["alpha", "rgb"] if img.mode in ("RGBA", "LA", "P") else ["rgb"]
    for mode in modes:
        bits = _lsb_stream(rgba, mode)
        head = _bits_to_bytes(bits[: 15 * 8 + 32])
        magic = head[:15]
        if magic not in STEALTH_MAGICS or STEALTH_MAGICS[magic][0] != mode:
            continue
        compressed = STEALTH_MAGICS[magic][1]
        nbits = struct.unpack(">I", head[15:19])[0]
        start = 15 * 8 + 32
        payload = _bits_to_bytes(bits[start:start + nbits])
        try:
            text = gzip.decompress(payload).decode("utf-8", "replace") if compressed \
                else payload.decode("utf-8", "replace")
        except Exception:
            text = f"<{len(payload)} bytes, decode failed>"
        return {"mode": mode, "compressed": compressed,
                "magic": magic.decode(), "text": text}
    return None


def _extract_prompt(report: MetaReport, texts: dict):
    """Pull prompt / negative prompt out of NAI or A1111 style metadata."""
    candidates = []
    if report.stealth:
        candidates.append(report.stealth["text"])
    for k in ("Comment", "parameters", "Description"):
        if k in texts:
            candidates.append(texts[k])
    for raw in candidates:
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and "Comment" in obj and isinstance(obj["Comment"], str):
                obj = json.loads(obj["Comment"])
            if isinstance(obj, dict):
                p = obj.get("prompt") or ""
                v4 = obj.get("v4_prompt", {}).get("caption", {}) if isinstance(obj.get("v4_prompt"), dict) else {}
                if not p and v4:
                    p = v4.get("base_caption", "")
                report.prompt = report.prompt or p
                if obj.get("seed") is not None and not report.seed:
                    report.seed = str(obj.get("seed"))
                report.negative = report.negative or obj.get("uc", "") or obj.get("negative_prompt", "")
                if report.prompt:
                    return
        except Exception:
            if "Negative prompt:" in raw:
                a, b = raw.split("Negative prompt:", 1)
                report.prompt = a.strip()
                report.negative = b.split("\n")[0].strip()
                return
    if not report.prompt and "Description" in texts:
        report.prompt = texts["Description"]


def inspect(path: str) -> MetaReport:
    r = MetaReport(path=path)
    try:
        r.size = os.path.getsize(path)
        with open(path, "rb") as f:
            data = f.read()
        texts = {}
        with Image.open(io.BytesIO(data)) as img:
            r.fmt = (img.format or "").upper()
            r.width, r.height = img.size
            if r.fmt == "PNG":
                for ctype, body, _ in _iter_png_chunks(data):
                    if ctype in (b"tEXt", b"iTXt", b"zTXt"):
                        k, v = _decode_png_text(ctype, body)
                        texts[k] = v
                        r.entries.append({"key": k, "value": v, "kind": ctype.decode()})
                    elif ctype not in PNG_KEEP_CHUNKS:
                        r.entries.append({"key": ctype.decode(), "value": f"{len(body)} bytes", "kind": "chunk"})
            else:
                exif = img.getexif()
                if exif:
                    from PIL.ExifTags import TAGS
                    for tag, val in exif.items():
                        name = TAGS.get(tag, str(tag))
                        sval = val.decode("utf-8", "replace") if isinstance(val, bytes) else str(val)
                        texts[name] = sval
                        r.entries.append({"key": name, "value": sval[:4000], "kind": "EXIF"})
                    try:
                        ifd = exif.get_ifd(0x8769)
                        for tag, val in ifd.items():
                            name = TAGS.get(tag, str(tag))
                            if name == "UserComment" and isinstance(val, bytes):
                                val = val[8:].decode("utf-16-be" if val[:8] == b"UNICODE\0" else "utf-8", "replace")
                            sval = val.decode("utf-8", "replace") if isinstance(val, bytes) else str(val)
                            texts[name] = sval
                            r.entries.append({"key": name, "value": sval[:4000], "kind": "EXIF"})
                    except Exception:
                        pass
                for k in ("xmp", "XML:com.adobe.xmp"):
                    if img.info.get(k):
                        r.entries.append({"key": "XMP", "value": str(img.info[k])[:4000], "kind": "XMP"})
                        break
                if img.info.get("icc_profile"):
                    r.entries.append({"key": "ICC Profile", "value": f"{len(img.info['icc_profile'])} bytes", "kind": "ICC"})
                if img.info.get("comment"):
                    c = img.info["comment"]
                    c = c.decode("utf-8", "replace") if isinstance(c, bytes) else str(c)
                    texts["Comment"] = c
                    r.entries.append({"key": "Comment", "value": c[:4000], "kind": "COM"})
            img.load()
            r.stealth = read_stealth(img)
        _extract_prompt(r, texts)
    except Exception as e:  # noqa: BLE001
        r.error = str(e)
    return r


# --------------------------------------------------------------------------- #
#  Removal
# --------------------------------------------------------------------------- #
@dataclass
class CleanOptions:
    keep_icc: bool = False          # keep color profile
    stealth_mode: str = "auto"      # auto | drop_alpha | scrub_lsb | off
    scrub_rgb_lsb: bool = False     # also randomize RGB LSB (paranoid)


def _clean_png_pixels(img: Image.Image, opt: CleanOptions, stealth: Optional[dict]) -> Image.Image:
    img.load()
    if img.mode == "P":
        img = img.convert("RGBA" if "transparency" in img.info else "RGB")
    elif img.mode not in ("RGB", "RGBA", "L", "LA", "I;16", "I"):
        img = img.convert("RGBA" if "A" in img.mode else "RGB")

    has_alpha = img.mode in ("RGBA", "LA")
    if has_alpha and opt.stealth_mode != "off":
        arr = np.array(img)
        alpha = arr[..., -1]
        # "effectively opaque": NAI output has a few stray 240–253 alpha pixels
        opaque = alpha.min() >= 200 and (alpha < 254).mean() < 0.001
        if opt.stealth_mode == "drop_alpha" or (opt.stealth_mode == "auto" and opaque):
            img = img.convert("RGB" if img.mode == "RGBA" else "L")
        else:
            # keep real transparency, randomize alpha LSB so nothing can be decoded
            noise = np.random.randint(0, 2, alpha.shape, dtype=np.uint8)
            arr[..., -1] = (alpha & 0xFE) | noise
            arr[..., -1][alpha == 0] = 0
            img = Image.fromarray(arr, img.mode)

    need_rgb = opt.scrub_rgb_lsb or (stealth and stealth.get("mode") == "rgb")
    if need_rgb and img.mode in ("RGB", "RGBA") and opt.stealth_mode != "off":
        arr = np.array(img)
        noise = np.random.randint(0, 2, arr[..., :3].shape, dtype=np.uint8)
        arr[..., :3] = (arr[..., :3] & 0xFE) | noise
        img = Image.fromarray(arr, img.mode)
    return img


def _clean_png(data: bytes, opt: CleanOptions) -> bytes:
    with Image.open(io.BytesIO(data)) as src:
        src.load()
        icc = src.info.get("icc_profile") if opt.keep_icc else None
        stealth = read_stealth(src)
        img = _clean_png_pixels(src.copy(), opt, stealth)
    out = io.BytesIO()
    kw = {"optimize": True, "pnginfo": PngImagePlugin.PngInfo()}
    if icc:
        kw["icc_profile"] = icc
    img.save(out, "PNG", **kw)
    # Final pass: drop any ancillary chunk Pillow may still have written.
    raw = out.getvalue()
    keep = [PNG_SIG]
    for ctype, _body, whole in _iter_png_chunks(raw):
        if ctype in PNG_KEEP_CHUNKS or (icc and ctype == b"iCCP"):
            keep.append(whole)
    return b"".join(keep)


def _clean_jpeg(data: bytes, opt: CleanOptions) -> bytes:
    """Remove APPn (except APP0 JFIF / Adobe APP14 / optional ICC) and COM without
    recompression. Walks every scan (progressive JPEGs have several) and stops at the
    first EOI, so appended thumbnails/payloads are cut off too."""
    if data[:2] != b"\xff\xd8":
        raise ValueError("Invalid JPEG")
    out = bytearray(b"\xff\xd8")
    pos = 2
    n = len(data)
    while pos < n:
        if data[pos] != 0xFF:
            raise ValueError("Corrupt JPEG marker")
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker == 0xD9:  # EOI – drop anything after it
            out += b"\xff\xd9"
            return bytes(out)
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            out += bytes([0xFF, marker])
            continue
        seglen = struct.unpack(">H", data[pos:pos + 2])[0]
        seg = data[pos:pos + seglen]
        pos += seglen
        if marker == 0xDA:  # SOS: header + entropy-coded data up to the next real marker
            out += b"\xff\xda" + seg
            start = pos
            while pos < n - 1:
                nxt = data[pos + 1]
                if data[pos] == 0xFF and nxt not in (0x00, 0xFF) and not 0xD0 <= nxt <= 0xD7:
                    break
                pos += 1
            else:
                pos = n
            out += data[start:pos]
            continue
        drop = False
        if marker == 0xFE:
            drop = True
        elif 0xE1 <= marker <= 0xEF:
            drop = not (marker == 0xE2 and opt.keep_icc and seg[2:14] == b"ICC_PROFILE\0")
            if marker == 0xEE and seg[2:7] == b"Adobe":
                drop = False  # Adobe APP14 affects color decoding
        elif marker == 0xE0:
            drop = seg[2:7] != b"JFIF\0"  # keep JFIF header, drop JFXX thumbnails etc.
        if not drop:
            out += bytes([0xFF, marker]) + seg
    out += b"\xff\xd9"
    return bytes(out)


def _clean_webp(data: bytes, opt: CleanOptions) -> bytes:
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("Invalid WebP")
    pos = 12
    chunks = []
    while pos + 8 <= len(data):
        fourcc = data[pos:pos + 4]
        size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
        body = data[pos + 8:pos + 8 + size]
        pos += 8 + size + (size & 1)
        chunks.append([fourcc, body])
    drop = {b"EXIF", b"XMP "}
    if not opt.keep_icc:
        drop.add(b"ICCP")
    chunks = [c for c in chunks if c[0] not in drop]
    for c in chunks:
        if c[0] == b"VP8X":
            flags = c[1][0]
            flags &= ~0x08  # EXIF
            flags &= ~0x04  # XMP
            if not any(x[0] == b"ICCP" for x in chunks):
                flags &= ~0x20
            c[1] = bytes([flags]) + c[1][1:]
    body = b"WEBP"
    for fourcc, b in chunks:
        body += fourcc + struct.pack("<I", len(b)) + b + (b"\0" if len(b) & 1 else b"")
    result = b"RIFF" + struct.pack("<I", len(body)) + body
    # WebP lossless/alpha can also carry stealth LSB data → handle via re-encode
    with Image.open(io.BytesIO(result)) as im:
        im.load()
        st = read_stealth(im)
        if st and opt.stealth_mode != "off":
            img = _clean_png_pixels(im.copy(), opt, st)
            out = io.BytesIO()
            img.save(out, "WEBP", lossless=True, quality=100, method=6)
            result = out.getvalue()
    return result


def clean_bytes(data: bytes, opt: CleanOptions) -> tuple[bytes, str]:
    with Image.open(io.BytesIO(data)) as probe:
        if getattr(probe, "is_animated", False) and getattr(probe, "n_frames", 1) > 1:
            raise ValueError("애니메이션 이미지(APNG/움직이는 WebP)는 원본 보호를 위해 건너뜀")
    if data[:8] == PNG_SIG:
        return _clean_png(data, opt), ".png"
    if data[:2] == b"\xff\xd8":
        return _clean_jpeg(data, opt), ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _clean_webp(data, opt), ".webp"
    raise ValueError("지원하지 않는 형식")


@dataclass
class OutputOptions:
    mode: str = "folder"            # folder | custom | overwrite | suffix
    folder_name: str = "cleaned"
    custom_dir: str = ""            # used when mode == "custom"
    rename: str = "keep"            # keep | random | sequence
    seq_start: int = 1
    keep_mtime: bool = False


def build_output_path(src: str, ext: str, out: OutputOptions, index: int) -> str:
    d, name = os.path.split(src)
    stem, orig_ext = os.path.splitext(name)
    if out.rename == "random":
        stem = uuid.uuid4().hex[:12]
    elif out.rename == "sequence":
        stem = f"image_{out.seq_start + index:04d}"
    ext = orig_ext if orig_ext.lower() in SUPPORTED_EXT and _same_kind(orig_ext, ext) else ext
    if out.mode == "overwrite":
        target_dir = d
    elif out.mode == "suffix":
        target_dir = d
        stem = stem + "_clean"
    elif out.mode == "custom":
        if not out.custom_dir:
            raise ValueError("저장 폴더가 지정되지 않았어요")
        target_dir = out.custom_dir
    else:
        target_dir = os.path.join(d, out.folder_name or "cleaned")
    os.makedirs(target_dir, exist_ok=True)
    path = os.path.join(target_dir, stem + ext)
    if out.mode != "overwrite" or os.path.abspath(path) != os.path.abspath(src):
        base, e = os.path.splitext(path)
        i = 1
        while os.path.exists(path) and os.path.abspath(path) != os.path.abspath(src):
            path = f"{base} ({i}){e}"
            i += 1
    return path


def _same_kind(a: str, b: str) -> bool:
    norm = lambda x: ".jpg" if x.lower() in (".jpg", ".jpeg") else x.lower()  # noqa: E731
    return norm(a) == norm(b)


def clean_file(src: str, opt: CleanOptions, out: OutputOptions, index: int = 0) -> dict:
    with open(src, "rb") as f:
        data = f.read()
    st = os.stat(src)
    cleaned, ext = clean_bytes(data, opt)
    dst = build_output_path(src, ext, out, index)
    tmp = dst + ".tmp"
    with open(tmp, "wb") as f:
        f.write(cleaned)
    os.replace(tmp, dst)
    if out.mode == "overwrite" and os.path.abspath(dst) != os.path.abspath(src):
        os.remove(src)  # renamed while overwriting
    if out.keep_mtime:
        os.utime(dst, (st.st_atime, st.st_mtime))
    after = inspect(dst)
    leftovers = [e["key"] for e in after.entries if not (opt.keep_icc and e["kind"] in ("ICC",) or opt.keep_icc and e["key"] == "iCCP")]
    return {
        "src": src, "dst": dst, "before": len(data), "after": len(cleaned),
        "verified": not leftovers and not after.stealth and not after.error,
        "leftovers": leftovers + (["stealth"] if after.stealth else []),
    }


def collect_files(paths, recursive: bool = True, skip_dir: str = "cleaned") -> list[str]:
    files = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, names in os.walk(p):
                dirs[:] = [x for x in dirs if x != skip_dir] if recursive else []
                for n in names:
                    if os.path.splitext(n)[1].lower() in SUPPORTED_EXT:
                        files.append(os.path.join(root, n))
        elif os.path.isfile(p) and os.path.splitext(p)[1].lower() in SUPPORTED_EXT:
            files.append(p)
    seen, uniq = set(), []
    for f in files:
        k = os.path.normcase(os.path.abspath(f))
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    return uniq
