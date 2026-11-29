import os
import io
import json
import zipfile
from uuid import uuid4
from PIL import Image
import pymupdf as fitz
from flask import jsonify

TOOLS = {
    'grayscale_pdf',
    'ocr_pdf',
    'make_pdf_searchable',
    'optimize_pdf_images',
    'pdf_file_size_analyzer',
    'pdf_page_size_checker',
    'pdf_font_inspector',
    'pdf_color_converter',
    'pdf_image_extractor',
}

MAX_PDF_BYTES = 150 * 1024 * 1024
MAX_PAGES = 300


def _save_bytes(data, folder, name):
    os.makedirs(folder, exist_ok=True)
    safe_name = f"{uuid4().hex[:10]}_{name}"
    path = os.path.join(folder, safe_name)
    with open(path, 'wb') as f:
        f.write(data)
    return safe_name


def _parse_int(value, default, minimum, maximum):
    try:
        parsed = int(float(str(value).strip()))
    except (TypeError, ValueError, AttributeError):
        return default
    return max(minimum, min(maximum, parsed))


def _pdf(files):
    valid_files = [f for f in (files or []) if f and getattr(f, 'filename', '')]
    if not valid_files:
        raise ValueError('Please upload a PDF file.')
    f = valid_files[0]
    if not f.filename.lower().endswith('.pdf'):
        raise ValueError('Please upload a valid PDF file.')
    try:
        f.stream.seek(0)
    except Exception:
        pass
    data = f.read()
    if not data:
        raise ValueError('The uploaded PDF is empty.')
    if not data.startswith(b'%PDF-'):
        raise ValueError('This file is not a valid PDF.')
    if len(data) > MAX_PDF_BYTES:
        raise ValueError('PDF size exceeds the 150 MB limit.')
    try:
        doc = fitz.open(stream=data, filetype='pdf')
    except Exception as e:
        raise ValueError('This PDF is invalid, damaged, or password protected.') from e
    if doc.needs_pass:
        doc.close()
        raise ValueError('This PDF is password protected. Unlock it first.')
    if doc.page_count < 1 or doc.page_count > MAX_PAGES:
        count = doc.page_count
        doc.close()
        raise ValueError(f'PDF must have between 1 and {MAX_PAGES} pages (found {count}).')
    return data, doc, f.filename


def _render_color_converted_pdf(doc, mode, dpi):
    out = fitz.open()
    try:
        scale = dpi / 72.0
        matrix = fitz.Matrix(scale, scale)

        for page in doc:
            if mode == 'rgb':
                pix = page.get_pixmap(matrix=matrix, colorspace=fitz.csRGB, alpha=False)
                if pix.width * pix.height > 25_000_000:
                    raise ValueError('Page raster resolution is too large for safe processing.')
                img_bytes = pix.tobytes('png')
            else:
                pix = page.get_pixmap(matrix=matrix, colorspace=fitz.csGRAY, alpha=False)
                if pix.width * pix.height > 25_000_000:
                    raise ValueError('Page raster resolution is too large for safe processing.')

                if mode == 'bw':
                    pil_img = Image.frombytes('L', (pix.width, pix.height), pix.samples)
                    bw_img = pil_img.point(lambda x: 0 if x < 160 else 255, mode='1').convert('L')
                    buf = io.BytesIO()
                    bw_img.save(buf, format='PNG', optimize=True)
                    img_bytes = buf.getvalue()
                else:
                    img_bytes = pix.tobytes('png')

            rect = page.rect
            new_page = out.new_page(width=rect.width, height=rect.height)
            new_page.insert_image(new_page.rect, stream=img_bytes)

        return out.tobytes(garbage=4, deflate=True)
    finally:
        out.close()


def process_optimize_ocr(tool, files, form, upload_folder):
    doc = None
    try:
        data, doc, original = _pdf(files)
        base = os.path.splitext(os.path.basename(original))[0] or 'document'

        if tool == 'pdf_file_size_analyzer':
            pages = [{
                'page': i + 1,
                'width_pt': round(p.rect.width, 2),
                'height_pt': round(p.rect.height, 2),
                'images': len(p.get_images(full=True)),
                'text_chars': len(p.get_text()),
            } for i, p in enumerate(doc)]
            report = {
                'file': original,
                'size_bytes': len(data),
                'size_kb': round(len(data) / 1024, 2),
                'pages': doc.page_count,
                'metadata': doc.metadata,
                'page_details': pages,
            }
            name = _save_bytes(
                json.dumps(report, indent=2, ensure_ascii=False).encode('utf-8'),
                upload_folder,
                base + '_file_analysis.json',
            )
            return jsonify(success=True, filename=name)

        if tool == 'pdf_page_size_checker':
            pages = [{
                'page': i + 1,
                'width_pt': round(p.rect.width, 2),
                'height_pt': round(p.rect.height, 2),
                'width_mm': round(p.rect.width * 25.4 / 72, 1),
                'height_mm': round(p.rect.height * 25.4 / 72, 1),
                'orientation': (
                    'Landscape' if p.rect.width > p.rect.height
                    else 'Portrait' if p.rect.height > p.rect.width
                    else 'Square'
                ),
            } for i, p in enumerate(doc)]
            name = _save_bytes(
                json.dumps({'file': original, 'pages': pages}, indent=2).encode('utf-8'),
                upload_folder,
                base + '_page_sizes.json',
            )
            return jsonify(success=True, filename=name)

        if tool == 'pdf_font_inspector':
            fonts = []
            for i, p in enumerate(doc):
                seen = set()
                for f in p.get_fonts(full=True):
                    key = (f[0], f[3], f[4])
                    if key not in seen:
                        seen.add(key)
                        fonts.append({
                            'page': i + 1,
                            'xref': f[0],
                            'name': f[3],
                            'type': f[4],
                            'encoding': f[5],
                        })
            name = _save_bytes(
                json.dumps({'file': original, 'fonts': fonts}, indent=2).encode('utf-8'),
                upload_folder,
                base + '_font_report.json',
            )
            return jsonify(success=True, filename=name)

        if tool == 'pdf_image_extractor':
            os.makedirs(upload_folder, exist_ok=True)
            name = f"{uuid4().hex[:10]}_{base}_images.zip"
            path = os.path.join(upload_folder, name)
            count = 0
            with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
                for pi, page in enumerate(doc):
                    for ii, img in enumerate(page.get_images(full=True), 1):
                        xref = img[0]
                        try:
                            info = doc.extract_image(xref)
                            ext = info.get('ext', 'bin')
                            z.writestr(f'page_{pi + 1}/image_{ii}.{ext}', info['image'])
                            count += 1
                        except Exception:
                            pass
                z.writestr('README.txt', f'Extracted {count} image(s) from {original}.')
            return jsonify(success=True, filename=name)

        if tool in ('grayscale_pdf', 'pdf_color_converter'):
            raw_mode = (
                (form or {}).get('color_mode')
                or (form or {}).get('mode')
                or (form or {}).get('color')
                or 'grayscale'
            ).strip().lower()

            if tool == 'grayscale_pdf':
                mode = 'grayscale'
            elif raw_mode in ('grayscale', 'greyscale', 'gray', 'grey'):
                mode = 'grayscale'
            elif raw_mode in ('rgb', 'color', 'colour', 'full color', 'full_color'):
                mode = 'rgb'
            elif raw_mode in ('black & white', 'black and white', 'bw', 'monochrome', 'b&w'):
                mode = 'bw'
            else:
                mode = 'grayscale'

            dpi_raw = (form or {}).get('dpi') or (form or {}).get('resolution') or 150
            dpi = _parse_int(dpi_raw, default=150, minimum=72, maximum=300)

            payload = _render_color_converted_pdf(doc, mode=mode, dpi=dpi)
            suffix_map = {
                'grayscale': '_grayscale.pdf',
                'rgb': '_rgb.pdf',
                'bw': '_bw.pdf',
            }
            name = _save_bytes(payload, upload_folder, base + suffix_map[mode])
            return jsonify(success=True, filename=name)

        if tool == 'optimize_pdf_images':
            quality = _parse_int((form or {}).get('quality', 65), default=65, minimum=35, maximum=95)
            max_dpi = _parse_int((form or {}).get('dpi', 150), default=150, minimum=72, maximum=300)
            replaced = set()
            for page in doc:
                for image in page.get_images(full=True):
                    xref = image[0]
                    if xref in replaced:
                        continue
                    try:
                        info = doc.extract_image(xref)
                        with Image.open(io.BytesIO(info['image'])) as raw_im:
                            im = raw_im.convert('RGB')
                            im.thumbnail((max_dpi * 20, max_dpi * 20), Image.Resampling.LANCZOS)
                            buff = io.BytesIO()
                            im.save(buff, format='JPEG', quality=quality, optimize=True)
                            page.replace_image(xref, stream=buff.getvalue())
                            replaced.add(xref)
                    except Exception:
                        continue
            payload = doc.tobytes(garbage=4, deflate=True, clean=True)
            name = _save_bytes(payload, upload_folder, base + '_optimized.pdf')
            return jsonify(success=True, filename=name)

        if tool in ('ocr_pdf', 'make_pdf_searchable'):
            try:
                import pytesseract
                from pytesseract import TesseractNotFoundError
            except ImportError as e:
                raise RuntimeError('OCR dependency missing. Install pytesseract and Tesseract OCR.') from e

            lang = ((form or {}).get('ocr_language') or (form or {}).get('language') or 'eng').strip() or 'eng'
            dpi = _parse_int((form or {}).get('dpi', 200), default=200, minimum=150, maximum=300)
            output = fitz.open()
            try:
                for page in doc:
                    if tool == 'make_pdf_searchable' and len(page.get_text().strip()) > 20:
                        output.insert_pdf(doc, from_page=page.number, to_page=page.number)
                        continue
                    pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), alpha=False)
                    with Image.open(io.BytesIO(pix.tobytes('png'))) as raw_page_img:
                        image = raw_page_img.convert('RGB')
                    try:
                        searchable = pytesseract.image_to_pdf_or_hocr(image, extension='pdf', lang=lang)
                    except TesseractNotFoundError as e:
                        raise RuntimeError(
                            'Tesseract OCR is not installed or not on PATH. Install Tesseract OCR, then restart Flask.'
                        ) from e
                    one = fitz.open('pdf', searchable)
                    try:
                        output.insert_pdf(one)
                    finally:
                        one.close()

                payload = output.tobytes(garbage=4, deflate=True)
            finally:
                output.close()

            name = _save_bytes(payload, upload_folder, base + '_searchable.pdf')
            return jsonify(success=True, filename=name)

        raise ValueError('Unknown Optimize & OCR PDF tool.')
    except ValueError as e:
        return jsonify(error=str(e)), 400
    except RuntimeError as e:
        return jsonify(error=str(e)), 500
    except Exception as exc:
        return jsonify(error=f'PDF processing failed: {str(exc)[:180]}'), 500
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass