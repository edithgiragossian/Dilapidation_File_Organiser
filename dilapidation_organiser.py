#!/usr/bin/env python3
from __future__ import annotations
import os, re, shutil, subprocess, tempfile, zipfile
from datetime import datetime
from pathlib import Path
from tkinter import Tk, StringVar, BooleanVar, Text, END, filedialog, messagebox, Label, Entry, Button, Checkbutton, Frame, Scrollbar, RIGHT, Y, BOTH, LEFT, X
from tkinter import ttk

SUPPORTED_IMAGES = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".jfif", ".tif", ".tiff"}
WORD_EXTS = {".docx", ".doc"}
OTHER_ACCEPTED = {".pdf"}
ARCHIVE_EXTS = {".zip", ".xip"}
ALL_ACCEPTED = SUPPORTED_IMAGES | WORD_EXTS | OTHER_ACCEPTED
REPORT_WORDS = {"dilapidation","report","photos","photo","images","image","inspection","condition","final","draft","doc","document"}


def _parse_photo_datetime(value):
    """Parse common EXIF/XMP/IPTC date values into a naive datetime."""
    if value is None:
        return None
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8", errors="ignore")
        except Exception:
            return None
    value = str(value).strip().replace("\x00", "")
    if not value:
        return None
    candidates = [
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y%m%d",
    ]
    # Normalise a trailing Z for %z.
    zvalue = value[:-1] + "+0000" if value.endswith("Z") else value
    for fmt in candidates:
        try:
            dt = datetime.strptime(zvalue, fmt)
            return dt.replace(tzinfo=None) if dt.tzinfo else dt
        except Exception:
            pass
    # Accept a date embedded in a longer metadata string.
    m = re.search(r"(\d{4})[-:](\d{2})[-:](\d{2})(?:[ T](\d{2}):(\d{2}):(\d{2}))?", value)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                            int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0))
        except Exception:
            return None
    return None


def embedded_photo_date(path):
    """Return (datetime, source_label) from embedded image metadata, best-first."""
    try:
        from PIL import Image, ExifTags, IptcImagePlugin
        with Image.open(path) as im:
            exif = im.getexif()
            named = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
            for key, label in [
                ("DateTimeOriginal", "EXIF DateTimeOriginal"),
                ("DateTimeDigitized", "EXIF DateTimeDigitized"),
                ("DateTime", "EXIF DateTime"),
            ]:
                dt = _parse_photo_datetime(named.get(key))
                if dt:
                    return dt, label

            # XMP may be exposed in image.info or embedded as raw XML.
            xmp_blobs = []
            for key, value in im.info.items():
                if "xmp" in str(key).lower() and value:
                    xmp_blobs.append(value)
            for blob in xmp_blobs:
                if isinstance(blob, bytes):
                    text = blob.decode("utf-8", errors="ignore")
                else:
                    text = str(blob)
                for tag in ("DateTimeOriginal", "CreateDate", "DateCreated", "MetadataDate"):
                    patterns = [
                        rf'{tag}=["\']([^"\']+)',
                        rf'<[^>]*{tag}[^>]*>([^<]+)',
                    ]
                    for pat in patterns:
                        m = re.search(pat, text, flags=re.I)
                        if m:
                            dt = _parse_photo_datetime(m.group(1))
                            if dt:
                                return dt, f"XMP {tag}"

            try:
                iptc = IptcImagePlugin.getiptcinfo(im) or {}
                date_created = iptc.get((2, 55))
                time_created = iptc.get((2, 60))
                if date_created:
                    d = date_created.decode(errors="ignore") if isinstance(date_created, bytes) else str(date_created)
                    t = time_created.decode(errors="ignore") if isinstance(time_created, bytes) else str(time_created or "000000")
                    dt = _parse_photo_datetime(d + " " + t[:6]) or _parse_photo_datetime(d)
                    if dt:
                        return dt, "IPTC Date Created"
            except Exception:
                pass
    except Exception:
        pass
    return None, None


def original_filesystem_fallback(path):
    """Read useful filesystem dates while still looking at the ORIGINAL source file."""
    try:
        st = os.stat(path)
        birth = getattr(st, "st_birthtime", None)  # available on macOS
        if birth and birth > 0:
            return datetime.fromtimestamp(birth), "macOS file creation date"
        if st.st_mtime > 0:
            return datetime.fromtimestamp(st.st_mtime), "file modified date"
    except Exception:
        pass
    return None, None


def best_original_photo_date(path):
    dt, source = embedded_photo_date(path)
    if dt:
        return dt, source
    return original_filesystem_fallback(path)


def format_stamp_date(dt):
    return f"{dt.day} {dt.strftime('%b %Y')}"


def _find_stamp_font(size):
    from PIL import ImageFont
    candidates = [
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/Library/Fonts/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    ]
    for candidate in candidates:
        try:
            if Path(candidate).exists():
                return ImageFont.truetype(candidate, size=size)
        except Exception:
            pass
    try:
        return ImageFont.truetype("Arial.ttf", size=size)
    except Exception:
        return ImageFont.load_default()


def stamp_photo_date(image_path, dt):
    """Burn a red '12 Aug 2026' style date into an image while preserving its file format/extension."""
    from PIL import Image, ImageDraw
    image_path = Path(image_path)
    ext = image_path.suffix.lower()

    # Pillow cannot reliably read/write HEIC/HEIF on a stock Mac Python install.
    # For those formats, use macOS sips only as a temporary bridge, then convert
    # the stamped PNG back to HEIC/HEIF at the original filename.
    if ext in {".heic", ".heif"}:
        sips = shutil.which("sips") or "/usr/bin/sips"
        with tempfile.TemporaryDirectory(prefix="dilap_stamp_") as td:
            td = Path(td)
            working_png = td / "working.png"
            result = subprocess.run([sips, "-s", "format", "png", str(image_path), "--out", str(working_png)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if result.returncode != 0 or not working_png.exists():
                raise RuntimeError("Could not prepare HEIC/HEIF photo for timestamping: " + (result.stderr or result.stdout).strip())
            stamp_photo_date(working_png, dt)
            fmt = "heic"  # sips writes HEIC-family output; keep the original .heic/.heif filename.
            result = subprocess.run([sips, "-s", "format", fmt, str(working_png), "--out", str(image_path)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if result.returncode != 0 or not image_path.exists() or image_path.stat().st_size < 100:
                raise RuntimeError("Could not write timestamped HEIC/HEIF photo: " + (result.stderr or result.stdout).strip())
        return

    with Image.open(image_path) as im:
        # Preserve orientation visually before drawing; organiser outputs ordinary JPEG pixels.
        try:
            from PIL import ImageOps
            im = ImageOps.exif_transpose(im)
        except Exception:
            im = im.copy()
        else:
            im = im.copy()

        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        elif im.mode == "L":
            im = im.convert("RGB")

        text = format_stamp_date(dt)
        font_size = max(18, round(im.width * 0.030))
        font = _find_stamp_font(font_size)
        draw = ImageDraw.Draw(im)
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

        # Match the supplied example: roughly 10% from the right and 8% from bottom.
        right_margin = max(18, round(im.width * 0.10))
        bottom_margin = max(18, round(im.height * 0.08))
        x = max(8, im.width - right_margin - tw)
        y = max(8, im.height - bottom_margin - th)
        draw.text((x, y), text, font=font, fill=(220, 30, 40))

        # Preserve the original file type. JPEG/JFIF are saved as JPEG; PNG and
        # TIFF remain PNG/TIFF. This means output names can be Photo 1.jpeg,
        # Photo 2.png, Photo 3.tiff, etc.
        if ext in {".jpg", ".jpeg", ".jfif"}:
            out_format = "JPEG"
            save_kwargs = {"format": out_format, "quality": 96, "subsampling": 0, "optimize": True}
        elif ext == ".png":
            out_format = "PNG"
            save_kwargs = {"format": out_format, "optimize": True}
        elif ext in {".tif", ".tiff"}:
            out_format = "TIFF"
            save_kwargs = {"format": out_format, "compression": "tiff_lzw"}
        else:
            # Any other Pillow-readable format is re-saved in its detected format.
            out_format = im.format or "PNG"
            save_kwargs = {"format": out_format}
        exif = im.info.get("exif")
        icc = im.info.get("icc_profile")
        dpi = im.info.get("dpi")
        if exif:
            save_kwargs["exif"] = exif
        if icc:
            save_kwargs["icc_profile"] = icc
        if dpi:
            save_kwargs["dpi"] = dpi

        tmp = image_path.with_name(image_path.name + ".stamping")
        im.save(tmp, **save_kwargs)
        os.replace(tmp, image_path)

def _open_for_pdf(path):
    """Open an output photo as a Pillow RGB image, bridging HEIC/HEIF through sips when needed."""
    from PIL import Image, ImageOps
    path = Path(path)
    ext = path.suffix.lower()
    if ext in {".heic", ".heif"}:
        sips = shutil.which("sips") or "/usr/bin/sips"
        td = tempfile.TemporaryDirectory(prefix="dilap_pdf_")
        temp_png = Path(td.name) / "image.png"
        result = subprocess.run([sips, "-s", "format", "png", str(path), "--out", str(temp_png)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if result.returncode != 0 or not temp_png.exists():
            td.cleanup()
            raise RuntimeError("Could not read HEIC/HEIF photo for PDF: " + (result.stderr or result.stdout).strip())
        im = Image.open(temp_png)
        im.load()
        im = ImageOps.exif_transpose(im).convert("RGB")
        td.cleanup()
        return im
    with Image.open(path) as src:
        im = ImageOps.exif_transpose(src)
        return im.convert("RGB").copy()


def create_photo_pdf(photo_paths, pdf_path, progress=None):
    """Create a clear A4 portrait PDF in the supplied 2-column x 3-row photo-sheet style.

    Pages are rendered at 240 dpi and saved with high JPEG quality / no chroma
    subsampling. This keeps timestamps and small photo details much clearer than
    the old 150 dpi/default-compression output without making the PDF enormous.
    """
    from PIL import Image, ImageDraw

    photo_paths = [Path(p) for p in photo_paths]
    if not photo_paths:
        return

    # A4 at 240 dpi. Six photographs per page, with filename caption below each.
    dpi = 240
    page_w, page_h = 1984, 2806
    margin_x, margin_y = 77, 211
    col_gap, row_gap = 34, 127
    cols, rows = 2, 3
    cell_w = (page_w - 2 * margin_x - col_gap) // cols
    cell_h = (page_h - 2 * margin_y - 2 * row_gap) // rows
    caption_h = 112
    image_h = cell_h - caption_h
    caption_font = _find_stamp_font(32)

    pages = []
    per_page = cols * rows
    total_pages = (len(photo_paths) + per_page - 1) // per_page
    for page_no, page_start in enumerate(range(0, len(photo_paths), per_page), start=1):
        if progress:
            progress("pdf", page_no - 1, total_pages, f"Creating photo PDF - page {page_no} of {total_pages}")
        page = Image.new("RGB", (page_w, page_h), "white")
        draw = ImageDraw.Draw(page)
        batch = photo_paths[page_start:page_start + per_page]
        for idx, photo_path in enumerate(batch):
            r, c = divmod(idx, cols)
            x0 = margin_x + c * (cell_w + col_gap)
            y0 = margin_y + r * (cell_h + row_gap)
            im = _open_for_pdf(photo_path)

            # Fit without cropping, preserving the original aspect ratio.
            scale = min(cell_w / im.width, image_h / im.height)
            nw = max(1, round(im.width * scale))
            nh = max(1, round(im.height * scale))
            if (nw, nh) != im.size:
                im = im.resize((nw, nh), Image.Resampling.LANCZOS)
            px = x0 + (cell_w - nw) // 2
            py = y0 + (image_h - nh) // 2
            page.paste(im, (px, py))

            caption = photo_path.name
            bbox = draw.textbbox((0, 0), caption, font=caption_font)
            tw = bbox[2] - bbox[0]
            tx = x0 + max(0, (cell_w - tw) // 2)
            ty = y0 + image_h + 72
            draw.text((tx, ty), caption, fill="black", font=caption_font)
        pages.append(page)
        if progress:
            progress("pdf", page_no, total_pages, f"Created photo PDF page {page_no} of {total_pages}")

    pdf_path = Path(pdf_path)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    first, rest = pages[0], pages[1:]
    first.save(
        pdf_path, "PDF", resolution=float(dpi), save_all=True, append_images=rest,
        quality=92, subsampling=0, optimize=True
    )


def natural_key(path_or_name):
    name = Path(path_or_name).name
    return [int(s) if s.isdigit() else s.lower() for s in re.split(r"(\d+)", name)]

def safe_component(value):
    value = value.strip()
    value = re.sub(r'[/:]+', "-", value)  # macOS-safe
    value = re.sub(r"\s+", " ", value).strip(" .-")
    return value

def detect_job_number(names):
    joined = " ".join(names)
    candidates = re.findall(r"(?<!\d)(\d{5,8})(?!\d)", joined)
    if not candidates:
        candidates = re.findall(r"(?<!\d)(\d{4,10})(?!\d)", joined)
    if not candidates:
        return ""
    counts = {}
    for c in candidates: counts[c] = counts.get(c, 0) + 1
    return max(counts, key=lambda c: (counts[c], -candidates.index(c)))

def detect_area(names, job_number=""):
    if job_number:
        e = re.escape(job_number)
        for name in names:
            stem = Path(name).stem
            for pat in [rf"{e}\s*[-_–—]\s*(.+?)\s*[-_–—]\s*dilapidation",
                        rf"{e}\s+(.+?)\s+dilapidation"]:
                m = re.search(pat, stem, flags=re.I)
                if m and m.group(1).strip(" -_–—"):
                    return m.group(1).strip(" -_–—")
    return ""

def extract_zip(zip_path, dest):
    """Extract ZIP archives robustly on macOS and expand nested ZIPs.

    Normal ZIPs use Python's zipfile module so entry timestamps can be retained.
    If Python rejects a ZIP that macOS can still open, fall back to /usr/bin/ditto.
    """
    archive_hints = {}
    zip_path = Path(zip_path)
    dest = Path(dest)

    def safe_extract_python(zpath, target_dir):
        with zipfile.ZipFile(zpath, "r") as zf:
            base = target_dir.resolve()
            for info in zf.infolist():
                target = (target_dir / info.filename).resolve()
                if os.path.commonpath([str(base), str(target)]) != str(base):
                    raise ValueError(f"Unsafe ZIP entry blocked: {info.filename}")
            for info in zf.infolist():
                zf.extract(info, target_dir)
                target = target_dir / info.filename
                if info.is_dir() or not target.exists():
                    continue
                try:
                    dt = datetime(*info.date_time)
                    archive_hints[str(target.resolve())] = (dt, "ZIP entry timestamp")
                    ts = dt.timestamp()
                    os.utime(target, (ts, ts))
                except Exception:
                    pass

    def extract_one(zpath, target_dir):
        zpath = Path(zpath)
        target_dir.mkdir(parents=True, exist_ok=True)

        # First choice: standard ZIP handling.
        if zipfile.is_zipfile(zpath):
            safe_extract_python(zpath, target_dir)
            return

        # macOS Archive Utility accepts some ZIP variants that Python's zipfile
        # rejects. `ditto -x -k` is Apple's built-in ZIP extractor.
        ditto = Path("/usr/bin/ditto")
        if ditto.exists():
            result = subprocess.run(
                [str(ditto), "-x", "-k", str(zpath), str(target_dir)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            if result.returncode == 0:
                return

        raise ValueError(
            f"Could not open archive '{zpath.name}'. It has a .zip name, but it is "
            "not a readable ZIP archive. It may be incomplete, corrupted, or a "
            "different archive type renamed as .zip."
        )

    extract_one(zip_path, dest)

    # Expand nested ZIPs too. Invalid/corrupt nested ZIPs are reported clearly
    # rather than producing the cryptic Python 'File is not a zip file' message.
    processed = set()
    while True:
        nested = [
            p for p in dest.rglob("*")
            if (
                p.is_file()
                and p.suffix.lower() == ".zip"
                and not p.name.startswith("._")
                and "__MACOSX" not in p.relative_to(dest).parts
                and str(p.resolve()) not in processed
            )
        ]
        if not nested:
            break
        for nested_zip in nested:
            processed.add(str(nested_zip.resolve()))
            nested_dest = nested_zip.parent / (nested_zip.stem + "_extracted")
            extract_one(nested_zip, nested_dest)

    return archive_hints


def extract_xip(xip_path, dest):
    """Expand a macOS .xip archive using Apple's built-in xip tool."""
    xip_path = Path(xip_path)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)

    tool = Path("/usr/bin/xip")
    if not tool.exists():
        raise ValueError("This Mac does not have the built-in xip extraction tool.")

    result = subprocess.run(
        [str(tool), "--expand", str(xip_path)],
        cwd=str(dest),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ValueError(
            f"Could not expand XIP archive '{xip_path.name}'. "
            + (detail if detail else "The XIP may be damaged or invalid.")
        )

    return {}

def flatten_supported_files(root):
    files=[]
    for p in root.rglob("*"):
        if not p.is_file():
            continue

        rel_parts = p.relative_to(root).parts

        # Ignore macOS archive metadata:
        #   __MACOSX/... and AppleDouble sidecar files such as ._IMG_0001.JPG
        if "__MACOSX" in rel_parts:
            continue
        if p.name.startswith("._"):
            continue

        # Ignore common temporary Office files.
        if p.name.startswith("~$"):
            continue

        if p.suffix.lower() in ALL_ACCEPTED:
            files.append(p)

    return sorted(files, key=lambda p: natural_key(str(p.relative_to(root))))

def convert_doc_to_docx(doc_path, output_dir):
    # On Mac, Microsoft Word conversion automation is intentionally not attempted.
    libreoffice = shutil.which("libreoffice") or shutil.which("soffice")
    if not libreoffice:
        raise RuntimeError(
            "The Word file is old .doc format. Please open it in Microsoft Word and Save As .docx first, "
            "then run the organiser again."
        )
    subprocess.run([libreoffice, "--headless", "--convert-to", "docx", "--outdir", str(output_dir), str(doc_path)],
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    converted = output_dir / f"{doc_path.stem}.docx"
    if not converted.exists():
        raise RuntimeError("Could not convert the .doc file to .docx.")
    return converted

def unique_destination(path):
    if not path.exists(): return path
    i=2
    while True:
        c = path.with_name(f"{path.name} ({i})")
        if not c.exists(): return c
        i += 1

def process_files(source_paths, job_number, area, destination_parent, log, add_timestamps=True, progress=None):
    job_number = safe_component(job_number)
    area = safe_component(area)
    if not job_number: raise ValueError("Job Number is required.")
    if not area: raise ValueError("Area is required.")

    destination_parent = Path(destination_parent)
    destination_parent.mkdir(parents=True, exist_ok=True)

    def report(stage, current=0, total=0, message=""):
        if progress:
            progress(stage, current, total, message)

    report("prepare", 0, 1, "Preparing job files...")

    with tempfile.TemporaryDirectory(prefix="dilapidation_") as temp_name:
        temp = Path(temp_name)
        working = temp / "input"; working.mkdir()
        ordered_sources=[]
        original_date_hints = {}

        for src_index, raw_src in enumerate(source_paths, start=1):
            # Tkinter normally returns a POSIX path on macOS, but expand "~" and
            # normalise it here so selected ZIPs/folders are handled consistently.
            src = Path(str(raw_src)).expanduser()
            bucket = working / f"{src_index:04d}"
            bucket.mkdir()

            if not src.exists():
                raise FileNotFoundError(
                    f"Selected input was not found:\n{src}\n\n"
                    "Please choose the ZIP/folder again. If it came from iCloud, "
                    "wait for Finder to finish downloading it first."
                )

            if src.is_dir():
                # IMPORTANT FIX:
                # Previously ZIP files INSIDE a selected folder were ignored because
                # .zip is not in ALL_ACCEPTED. We now copy normal supported files AND
                # automatically extract every ZIP found anywhere inside the folder.
                children = sorted(
                    [p for p in src.rglob("*") if p.is_file()],
                    key=lambda p: natural_key(str(p.relative_to(src)))
                )

                for child in children:
                    rel_parts = child.relative_to(src).parts
                    if "__MACOSX" in rel_parts or child.name.startswith("._") or child.name.startswith("~$"):
                        continue

                    if child.suffix.lower() in ARCHIVE_EXTS:
                        rel = child.relative_to(src)
                        archive_dest = bucket / "_unzipped" / rel.parent / f"{child.stem}_extracted"
                        archive_dest.mkdir(parents=True, exist_ok=True)
                        if child.suffix.lower() == ".zip":
                            log(f"Unzipping: {child.name}")
                            original_date_hints.update(extract_zip(child, archive_dest))
                        else:
                            log(f"Expanding XIP: {child.name}")
                            original_date_hints.update(extract_xip(child, archive_dest))
                        continue

                    if child.suffix.lower() in ALL_ACCEPTED:
                        dest = bucket / child.relative_to(src)
                        dest.parent.mkdir(parents=True, exist_ok=True)

                        # Capture the original image date BEFORE copying.
                        if child.suffix.lower() in SUPPORTED_IMAGES:
                            original_date_hints[str(dest.resolve())] = best_original_photo_date(child)

                        shutil.copy2(child, dest)

            elif src.is_file() and src.suffix.lower() in ARCHIVE_EXTS:
                if src.name.startswith("._"):
                    log(f"Ignored macOS metadata sidecar: {src.name}")
                    continue
                if src.suffix.lower() == ".zip":
                    log(f"Unzipping: {src.name}")
                    original_date_hints.update(extract_zip(src, bucket))
                else:
                    log(f"Expanding XIP: {src.name}")
                    original_date_hints.update(extract_xip(src, bucket))

            elif src.is_file() and src.suffix.lower() in ALL_ACCEPTED:
                dest = bucket / src.name
                if src.suffix.lower() in SUPPORTED_IMAGES:
                    original_date_hints[str(dest.resolve())] = best_original_photo_date(src)
                shutil.copy2(src, dest)

            else:
                log(f"Skipped unsupported source: {src}")

            ordered_sources.extend(flatten_supported_files(bucket))

        word_files=[p for p in ordered_sources if p.suffix.lower() in WORD_EXTS]
        photos=[p for p in ordered_sources if p.suffix.lower() in SUPPORTED_IMAGES]
        pdfs=[p for p in ordered_sources if p.suffix.lower()==".pdf"]

        if not word_files: raise ValueError("No Word document (.docx or .doc) was found.")
        ranked=sorted(word_files,key=lambda p:(-int("dilapidation" in p.name.lower()),-int("report" in p.name.lower()),natural_key(p.name)))
        chosen=ranked[0]
        if len(word_files)>1: log(f"Multiple Word files found; using: {chosen.name}")

        job_folder=unique_destination(destination_parent/job_number)
        job_folder.mkdir()
        report_dest=job_folder/f"{job_number}-{area}-Dilapidation Report.docx"
        if chosen.suffix.lower()==".docx":
            shutil.copy2(chosen,report_dest)
        else:
            shutil.copy2(convert_doc_to_docx(chosen,temp),report_dest)

        photo_folder=job_folder/f"{job_number}-{area}-Dilapidation Photos"
        photo_folder.mkdir()
        if not photos:
            detected = ", ".join(p.name for p in ordered_sources[:25]) or "none"
            shutil.rmtree(job_folder, ignore_errors=True)
            raise ValueError(
                "No photos were found. I checked JPG, JPEG, PNG, HEIC, HEIF, JFIF, "
                "TIF and TIFF files, including photos inside nested ZIPs. "
                "Detected supported files: " + detected
            )

        # Preserve every supported photo's original format/extension.
        # Files are copied first, then timestamped in-place in the same format.
        failed = []

        if add_timestamps:
            try:
                import PIL  # noqa: F401
            except Exception:
                shutil.rmtree(job_folder, ignore_errors=True)
                raise RuntimeError(
                    "Photo date stamping and PDF creation require Pillow. Close the organiser and reopen it using the supplied launcher; "
                    "the launcher will install Pillow automatically on first use."
                )

        output_photos = []
        if add_timestamps:
            report("timestamp", 0, len(photos), f"Timestamping photos - 0 of {len(photos)}")
        else:
            report("timestamp", len(photos), len(photos), "Timestamping skipped")
        for i, photo in enumerate(photos, start=1):
            original_ext = photo.suffix or ".jpg"
            dest = photo_folder / f"Photo {i}{original_ext}"
            try:
                shutil.copy2(photo, dest)
                log(f"Photo {i}: {photo.name} -> {dest.name} (original format preserved)")

                if add_timestamps:
                    # Embedded metadata is checked first on the actual image bytes. If absent,
                    # use the date captured from the ORIGINAL source file / ZIP entry.
                    dt, date_source = embedded_photo_date(photo)
                    if not dt:
                        dt, date_source = original_date_hints.get(str(photo.resolve()), (None, None))
                    if not dt:
                        dt, date_source = original_filesystem_fallback(photo)
                    if dt:
                        stamp_photo_date(dest, dt)
                        log(f"Photo {i}: date stamp {format_stamp_date(dt)} ({date_source or 'date metadata'})")
                    else:
                        log(f"Photo {i}: WARNING - no reliable date found; timestamp not applied")

                output_photos.append(dest)
                if add_timestamps:
                    report("timestamp", i, len(photos), f"Timestamping photos - {i} of {len(photos)}")
            except Exception as exc:
                failed.append((i, photo.name, str(exc)))
                dest.unlink(missing_ok=True)

        if failed:
            details = "; ".join(
                f"Photo {i} ({name}): {reason or 'processing failed'}"
                for i, name, reason in failed[:10]
            )
            shutil.rmtree(job_folder, ignore_errors=True)
            raise ValueError(
                "One or more photos could not be processed. "
                "No incomplete job folder was kept. Problem files: " + details
            )

        report("timestamp_done", len(photos), len(photos), "Timestamping complete")

        photo_pdf = job_folder / f"{job_number}-{area}-Dilapidation Photos.pdf"
        report("pdf", 0, max(1, (len(output_photos) + 5) // 6), "Creating photo PDF...")
        try:
            create_photo_pdf(output_photos, photo_pdf, progress=progress)
            log(f"Photo PDF created: {photo_pdf.name} (6 photos per page, original filenames shown, high-quality output)")
            report("pdf_done", 1, 1, "Photo PDF complete")
        except Exception as exc:
            shutil.rmtree(job_folder, ignore_errors=True)
            raise ValueError("Could not create the photo PDF. No incomplete job folder was kept. " + str(exc))

        if pdfs:
            support=job_folder/"Supporting Files"; support.mkdir()
            for i,pdf in enumerate(pdfs,start=1):
                name=pdf.name if len(pdfs)==1 else f"Supporting PDF {i}.pdf"
                shutil.copy2(pdf,support/name)

        log(f"Created: {job_folder}")
        log(f"Word report renamed correctly.")
        log(f"Photos processed and renamed successfully: {len(photos)}")
        log(f"Photo PDF: {photo_pdf.name}")
        log("Photo date stamping: " + ("ON" if add_timestamps else "OFF"))
        log("macOS metadata files (._* and __MACOSX) were ignored.")
        report("finished", 1, 1, "Job complete")
        return job_folder

class App:
    def __init__(self,root):
        self.root=root
        root.title("Dilapidation File Organiser")
        root.geometry("820x710")
        self.sources=[]

        top=Frame(root); top.pack(fill=X,padx=12,pady=10)
        Button(top,text="Choose ZIP / Files",command=self.pick_files).pack(side=LEFT,padx=(0,8))
        Button(top,text="Choose Folder",command=self.pick_folder).pack(side=LEFT,padx=(0,8))
        Button(top,text="Clear",command=self.clear).pack(side=LEFT)

        f=Frame(root); f.pack(fill=X,padx=12,pady=4)
        Label(f,text="Job Number:",width=12,anchor="w").grid(row=0,column=0,sticky="w")
        self.job=StringVar(); Entry(f,textvariable=self.job,width=30).grid(row=0,column=1,sticky="we",padx=5)
        Label(f,text="Area:",width=12,anchor="w").grid(row=1,column=0,sticky="w",pady=(6,0))
        self.area=StringVar(); Entry(f,textvariable=self.area,width=50).grid(row=1,column=1,sticky="we",padx=5,pady=(6,0))
        Label(f,text="Save to:",width=12,anchor="w").grid(row=2,column=0,sticky="w",pady=(6,0))
        self.output=StringVar(value=str(Path.home()/"Desktop"))
        Entry(f,textvariable=self.output,width=50).grid(row=2,column=1,sticky="we",padx=5,pady=(6,0))
        Button(f,text="Browse",command=self.pick_output).grid(row=2,column=2,padx=5,pady=(6,0))
        f.columnconfigure(1,weight=1)

        self.add_timestamps = BooleanVar(value=True)
        Checkbutton(
            root,
            text="Add photo date stamp (uses camera metadata first, then original Mac/ZIP file date)",
            variable=self.add_timestamps
        ).pack(anchor="w", padx=12, pady=(8, 2))

        # Internal job progress display. It shows both the current operation and
        # completed milestones, so long photo batches do not look frozen.
        progress_frame = Frame(root)
        progress_frame.pack(fill=X, padx=12, pady=(10, 2))
        self.status_text = StringVar(value="Ready")
        self.timestamp_status = StringVar(value="Timestamping: waiting")
        self.pdf_status = StringVar(value="Photo PDF: waiting")
        Label(progress_frame, textvariable=self.status_text, anchor="w").pack(fill=X)
        self.progressbar = ttk.Progressbar(progress_frame, orient="horizontal", mode="determinate", maximum=100)
        self.progressbar.pack(fill=X, pady=(4, 4))
        stages = Frame(progress_frame)
        stages.pack(fill=X)
        Label(stages, textvariable=self.timestamp_status, anchor="w").pack(side=LEFT, expand=True, fill=X)
        Label(stages, textvariable=self.pdf_status, anchor="e").pack(side=RIGHT, expand=True, fill=X)

        Label(root,text="Selected input:").pack(anchor="w",padx=12,pady=(8,2))
        self.input=Text(root,height=9,wrap="word"); self.input.pack(fill=BOTH,expand=False,padx=12); self.input.configure(state="disabled")
        Button(root,text="ORGANISE FILES",command=self.run,height=2).pack(fill=X,padx=12,pady=12)

        Label(root,text="Activity:").pack(anchor="w",padx=12,pady=(2,2))
        lf=Frame(root); lf.pack(fill=BOTH,expand=True,padx=12,pady=(0,12))
        sb=Scrollbar(lf); sb.pack(side=RIGHT,fill=Y)
        self.logbox=Text(lf,wrap="word",yscrollcommand=sb.set); self.logbox.pack(fill=BOTH,expand=True); sb.config(command=self.logbox.yview)

    def set_progress(self, stage, current=0, total=0, message=""):
        if total and total > 0:
            pct = max(0, min(100, (current / total) * 100))
        else:
            pct = 0
        self.progressbar["value"] = pct
        if message:
            self.status_text.set(message)

        if stage == "timestamp":
            self.timestamp_status.set(f"Timestamping: {current}/{total}" if total else "Timestamping: working")
        elif stage == "timestamp_done":
            self.timestamp_status.set("Timestamping: COMPLETE")
            self.progressbar["value"] = 100
        elif stage == "pdf":
            self.pdf_status.set(f"Photo PDF: {current}/{total} pages" if total else "Photo PDF: working")
        elif stage == "pdf_done":
            self.pdf_status.set("Photo PDF: COMPLETE")
            self.progressbar["value"] = 100
        elif stage == "finished":
            self.timestamp_status.set("Timestamping: COMPLETE" if self.add_timestamps.get() else "Timestamping: SKIPPED")
            self.pdf_status.set("Photo PDF: COMPLETE")
            self.progressbar["value"] = 100
            self.status_text.set("Job complete")
        elif stage == "prepare":
            self.progressbar["value"] = 0

        self.root.update_idletasks()

    def log(self,msg):
        self.logbox.insert(END,msg+"\n"); self.logbox.see(END); self.root.update_idletasks()

    def refresh(self):
        self.input.configure(state="normal"); self.input.delete("1.0",END)
        for p in self.sources:self.input.insert(END,p+"\n")
        self.input.configure(state="disabled"); self.autodetect()

    def pick_files(self):
        p = filedialog.askopenfilenames(
            title="Choose ZIP / XIP, Word, PDF or photos",
            filetypes=[
                ("Supported job files", "*.zip *.xip *.docx *.doc *.pdf *.jpg *.jpeg *.png *.heic *.heif *.jfif *.tif *.tiff"),
                ("ZIP / XIP archives", "*.zip *.xip"),
                ("All files", "*.*"),
            ],
        )
        if p:
            self.sources.extend([x for x in p if x not in self.sources])
            self.refresh()

    def pick_folder(self):
        p = filedialog.askdirectory(
            title="Choose job folder (ZIP/XIP archives inside it will be expanded automatically)"
        )
        if p and p not in self.sources:
            self.sources.append(p)
            self.refresh()

    def pick_output(self):
        p=filedialog.askdirectory(title="Choose output location")
        if p:self.output.set(p)

    def clear(self):
        self.sources=[]; self.job.set(""); self.area.set(""); self.refresh(); self.logbox.delete("1.0",END); self.status_text.set("Ready"); self.timestamp_status.set("Timestamping: waiting"); self.pdf_status.set("Photo PDF: waiting"); self.progressbar["value"] = 0

    def detection_names(self):
        names=[]
        for raw in self.sources:
            p=Path(raw); names.append(p.name)
            if p.is_dir():
                try:names.extend(x.name for x in p.rglob("*") if x.is_file())
                except:pass
            elif p.suffix.lower()==".zip":
                try:
                    with zipfile.ZipFile(p,"r") as zf:names.extend(Path(n).name for n in zf.namelist())
                except:pass
        return names

    def autodetect(self):
        names=self.detection_names()
        if not self.job.get().strip():
            j=detect_job_number(names)
            if j:self.job.set(j)
        if not self.area.get().strip():
            a=detect_area(names,self.job.get().strip())
            if a:self.area.set(a)

    def run(self):
        if not self.sources:
            messagebox.showerror("No input","Choose a ZIP/XIP, folder, or files first."); return
        self.logbox.delete("1.0",END)
        self.status_text.set("Starting...")
        self.timestamp_status.set("Timestamping: waiting")
        self.pdf_status.set("Photo PDF: waiting")
        self.progressbar["value"] = 0
        try:
            folder=process_files(self.sources,self.job.get(),self.area.get(),self.output.get(),self.log,self.add_timestamps.get(),self.set_progress)
            messagebox.showinfo("Finished",f"Done!\n\nCreated:\n{folder}")
        except Exception as e:
            self.log("ERROR: "+str(e)); messagebox.showerror("Could not organise files",str(e))

if __name__ == "__main__":
    root=Tk()
    App(root)
    root.mainloop()
