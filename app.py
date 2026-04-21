from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
import pdfplumber
import os
import json
import shutil
import subprocess
import uuid
from werkzeug.utils import secure_filename
import fitz  # PyMuPDF
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas
from google.cloud import vision
import re
import traceback
import csv
import math
import hashlib
from datetime import datetime, timezone, timedelta

app = Flask(__name__)
CORS(app)

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = os.path.join(
    _BASE_DIR, "seizou-zumen-search-d585547d9875.json"
)

UPLOAD_FOLDER = 'uploads'
ALLOWED_EXTENSIONS = {'pdf', 'pptx', 'docx', 'xls', 'xlsx', 'txt', 'md'}
RENDER_DPI = 150
TEXT_DPI = 72
PNG_DPI = 300
PNG_OCR_DPI = 150
PNG_OCR_MAX_DIM = 4096
CACHE_DIR = os.path.join(UPLOAD_FOLDER, ".ocr_cache")

if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)
if not os.path.exists(CACHE_DIR):
    os.makedirs(CACHE_DIR, exist_ok=True)

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def ensure_soffice_available():
    if shutil.which('soffice') is None:
        raise RuntimeError('LibreOffice (soffice) が見つかりません。インストールして PATH に追加してください。')

def convert_office_to_pdf(input_path, output_dir):
    ensure_soffice_available()
    tmp_dir = os.path.join(output_dir, f"_tmp_{uuid.uuid4().hex}")
    os.makedirs(tmp_dir, exist_ok=True)

    try:
        subprocess.run(
            ['soffice', '--headless', '--convert-to', 'pdf', '--outdir', tmp_dir, input_path],
            check=True,
            capture_output=True,
            text=True
        )
    except subprocess.CalledProcessError as e:
        stderr = e.stderr.strip() if e.stderr else '不明なエラー'
        raise RuntimeError(f'PDF変換に失敗しました: {stderr}')

    generated = [f for f in os.listdir(tmp_dir) if f.lower().endswith('.pdf')]
    if not generated:
        raise RuntimeError('PDF変換に失敗しました: 生成ファイルが見つかりません。')

    generated_path = os.path.join(tmp_dir, generated[0])
    output_name = f"{uuid.uuid4().hex}.pdf"
    output_path = os.path.join(output_dir, output_name)
    shutil.move(generated_path, output_path)

    shutil.rmtree(tmp_dir, ignore_errors=True)
    return output_path, output_name

def convert_text_to_pdf(input_path, output_dir):
    with open(input_path, 'r', encoding='utf-8', errors='replace') as f:
        text = f.read()

    output_name = f"{uuid.uuid4().hex}.pdf"
    output_path = os.path.join(output_dir, output_name)

    c = canvas.Canvas(output_path, pagesize=A4)
    width, height = A4
    margin = 40
    line_height = 14
    y = height - margin

    for paragraph in text.splitlines():
        lines = simpleSplit(paragraph, 'Helvetica', 11, width - margin * 2)
        if not lines:
            lines = ['']
        for line in lines:
            if y < margin:
                c.showPage()
                y = height - margin
            c.setFont('Helvetica', 11)
            c.drawString(margin, y, line)
            y -= line_height

    c.save()
    return output_path, output_name

def ensure_pdf(filepath, filename):
    ext = filename.rsplit('.', 1)[1].lower()
    if ext == 'pdf':
        return filepath, filename

    if ext in {'pptx', 'docx', 'xls', 'xlsx'}:
        return convert_office_to_pdf(filepath, app.config['UPLOAD_FOLDER'])

    if ext in {'txt', 'md'}:
        return convert_text_to_pdf(filepath, app.config['UPLOAD_FOLDER'])

    raise RuntimeError('未対応のファイル形式です。')

@app.route('/upload', methods=['POST'])
def upload_file():
    files = []
    if 'files' in request.files:
        files = request.files.getlist('files')
    elif 'file' in request.files:
        files = [request.files['file']]

    if not files:
        return jsonify({'error': 'ファイルが選択されていません'}), 400

    if len(files) > 8:
        return jsonify({'error': '一度にアップロードできるのは最大8ファイルまでです'}), 400

    results = []
    csv_rows = []
    combined_reports = []

    for file in files:
        if not file or file.filename == '':
            continue
        if not allowed_file(file.filename):
            return jsonify({'error': '無効なファイル形式です。対応形式: pdf, pptx, docx, xls, xlsx, txt, md'}), 400
        try:
            result = process_uploaded_file(file)
            results.append(result)
            ocr_diff = result.get("ocr_diff", {})
            csv_rows.append(
                [
                    result.get("original_filename", ""),
                    f"{ocr_diff.get('pdf_ocr_cer', 0):.1f}",
                    f"{ocr_diff.get('png_ocr_cer', 0):.1f}",
                    f"{ocr_diff.get('pdf_ocr_wer', 0):.1f}",
                    f"{ocr_diff.get('png_ocr_wer', 0):.1f}",
                    f"{ocr_diff.get('pdf_detect_rate', 0):.1f}",
                    f"{ocr_diff.get('png_detect_rate', 0):.1f}",
                ]
            )
            combined_reports.append(
                {
                    "filename": result.get("original_filename", ""),
                    "groups": build_image_text_report_lines(ocr_diff.get("image_text_groups", [])),
                }
            )
        except Exception as e:
            app.logger.exception("upload failed")
            traceback.print_exc()
            return jsonify({'error': f'PDFの読み込みに失敗しました: {str(e)}'}), 500

    if not results:
        return jsonify({'error': 'ファイルが選択されていません'}), 400

    csv_filename = write_summary_csv(csv_rows, app.config['UPLOAD_FOLDER'])
    combined_report_filename = write_combined_image_text_report(combined_reports, app.config['UPLOAD_FOLDER'])
    preview = results[0]

    return jsonify({
        'success': True,
        'preview': preview,
        'files': results,
        'csv_filename': csv_filename,
        'combined_image_text_report': combined_report_filename
    })

def points_to_pixels(points, dpi=72):
    """ポイントをピクセルに変換
    1ポイント = 1/72インチ
    DPIが72の場合、1ポイント = 1ピクセル
    """
    return points * (dpi / 72.0)

def get_ocr_text_with_coordinates(image_bytes):
    """
    画像を受け取り、その画像をOCRでテキスト検出する
    Args:
        image_bytes (bytes): 画像のバイナリデータ
    Returns:
        str: テキストとその座標
    """
    try:
        # Google Cloud Vision APIクライアントの作成
        client = vision.ImageAnnotatorClient()

        # 画像をバイナリ形式で読み込む
        image_vision = vision.Image(content=image_bytes)

        # テキスト検出を行う
        response = client.text_detection(image=image_vision)
        texts = response.text_annotations

        if texts:
            # 最初のテキストは全体のテキスト結果なのでスキップ
            text_annotations = texts[1:]

            if text_annotations:
                text_data = extract_text_data(text_annotations)
                combined_text = combine_adjacent_texts(text_data)
                return filter_text_data(combined_text)
            raise ValueError("有効な結果が得られませんでした")

    except Exception as e:
        raise ValueError("図面の解析に失敗しました") from e

def get_ocr_symbols_with_coordinates(image_bytes):
    """
    画像を受け取り、その画像をOCRで文字（Symbol）単位で検出する
    """
    try:
        client = vision.ImageAnnotatorClient()
        image_vision = vision.Image(content=image_bytes)
        response = client.document_text_detection(image=image_vision)
        annotation = response.full_text_annotation
        if not annotation or not annotation.pages:
            return []

        symbols = []
        for page in annotation.pages:
            for block in page.blocks:
                for paragraph in block.paragraphs:
                    for word in paragraph.words:
                        for symbol in word.symbols:
                            vertices = symbol.bounding_box.vertices
                            if not vertices:
                                continue
                            x_min = min(v.x for v in vertices)
                            y_min = min(v.y for v in vertices)
                            x_max = max(v.x for v in vertices)
                            y_max = max(v.y for v in vertices)
                            symbols.append(
                                {
                                    "text": symbol.text,
                                    "x_min": x_min,
                                    "y_min": y_min,
                                    "x_max": x_max,
                                    "y_max": y_max,
                                }
                            )
        if not symbols:
            return []
        symbols.sort(key=lambda t: (t["y_min"], t["x_min"]))
        return symbols
    except Exception as e:
        raise ValueError("図面の解析に失敗しました") from e

def get_ocr_chars_with_coordinates(image_bytes):
    """
    画像を受け取り、その画像をOCRで文字単位で検出する
    """
    try:
        client = vision.ImageAnnotatorClient()
        image_vision = vision.Image(content=image_bytes)
        response = client.text_detection(image=image_vision)
        texts = response.text_annotations

        if texts:
            text_annotations = texts[1:]
            if text_annotations:
                text_data = extract_text_data(text_annotations)
                return filter_text_data(text_data)
            raise ValueError("有効な結果が得られませんでした")

    except Exception as e:
        raise ValueError("図面の解析に失敗しました") from e

def extract_text_data(text_annotations):
    """
    OCRの結果からテキストとバウンディングボックス情報を抽出し、
    Y座標 → X座標 の順でソートする。
    """
    text_data = []

    for text in text_annotations:
        vertices = text.bounding_poly.vertices
        x_min = min(v.x for v in vertices)
        y_min = min(v.y for v in vertices)
        x_max = max(v.x for v in vertices)
        y_max = max(v.y for v in vertices)
        # Calculate width and height from bounding box
        width = max(1, x_max - x_min)  # Ensure minimum width of 1 to avoid division by zero
        height = max(1, y_max - y_min)  # Ensure minimum height of 1 to avoid division by zero
        
        text_data.append(
            {
                "text": text.description,
                "x_min": x_min,
                "y_min": y_min,
                "x_max": x_max,
                "y_max": y_max,
                "width": width,
                "height": height,
            }
        )

    # テキストデータを Y座標 → X座標 の順でソート
    text_data.sort(key=lambda t: (t["y_min"], t["x_min"]))

    return text_data


def combine_adjacent_texts(text_data):
    """
    隣接する文字を結合し、単語単位にする。
    OCRとpdfplumberの両方で同じルールを使う。
    """
    combined_texts = []
    current_line = []

    for text_info in text_data:
        if not current_line:
            current_line.append(text_info)
            continue

        last_text = current_line[-1]

        # 同一行判定は高さ基準で緩めにする
        line_height = max(last_text["height"], text_info["height"], 1)
        threshold_y = line_height * 0.6

        # 横方向の結合は文字幅ではなく高さ基準で緩めにする
        gap_x = abs(text_info["x_min"] - last_text["x_max"])
        threshold_x = line_height * 1.2

        if (
            abs(text_info["y_min"] - last_text["y_min"]) <= threshold_y
            and gap_x <= threshold_x
        ):
            current_line.append(text_info)
        else:
            text = {
                "text": "".join(t["text"] for t in current_line),
                "x_min": min(t["x_min"] for t in current_line),
                "y_min": min(t["y_min"] for t in current_line),
                "x_max": max(t["x_max"] for t in current_line),
                "y_max": max(t["y_max"] for t in current_line),
            }
            combined_texts.append(text)
            current_line = [text_info]

    if current_line:
        text = {
            "text": "".join(t["text"] for t in current_line),
            "x_min": min(t["x_min"] for t in current_line),
            "y_min": min(t["y_min"] for t in current_line),
            "x_max": max(t["x_max"] for t in current_line),
            "y_max": max(t["y_max"] for t in current_line),
        }
        combined_texts.append(text)

    return combined_texts


def filter_text_data(text_data):
    """
    textが1文字かつ記号である場合、そのオブジェクトを削除する。
    """
    pattern = r"[!-\/:-@\[-`{-~、-〜「」【】『』（）〔〕［］｛｝〈〉《》＊？．，。・：；％！＃＠＆＜＞＼｜￥＄＾＊＋〜]"

    regex = re.compile(pattern)

    filtered_data = [
        entry for entry in text_data if not (len(entry["text"]) == 1 and regex.match(entry["text"]))
    ]

    return filtered_data

def normalize_text(value: str) -> str:
    if not value:
        return ""
    normalized = value.strip().lower()
    if not normalized:
        return ""
    normalized = re.sub(r"\s+", "", normalized)
    normalized = re.sub(r"[!-\/:-@\[-`{-~、-〜「」【】『』（）〔〕［］｛｝〈〉《》＊？．，。・：；％！＃＠＆＜＞＼｜￥＄＾＊＋〜]", "", normalized)
    return normalized

def normalize_text_for_wer(value: str) -> str:
    if not value:
        return ""
    normalized = value.strip().lower()
    if not normalized:
        return ""
    normalized = re.sub(r"[!-\/:-@\[-`{-~、-〜「」【】『』（）〔〕［］｛｝〈〉《》＊？．，。・：；％！＃＠＆＜＞＼｜￥＄＾＊＋〜]", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized

def timestamp_str():
    jst = timezone(timedelta(hours=9), "JST")
    return datetime.now(jst).strftime("%Y%m%d_%H%M%S_%f%z")

def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def cache_path_for_hash(file_hash: str) -> str:
    return os.path.join(CACHE_DIR, f"{file_hash}.json")

def load_ocr_cache(file_hash: str, text_data):
    cache_path = cache_path_for_hash(file_hash)
    if not os.path.exists(cache_path):
        return None

    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None

    params = data.get("params", {})
    if params.get("render_dpi") != RENDER_DPI:
        return None
    if params.get("png_ocr_dpi") != PNG_OCR_DPI or params.get("png_max_dim") != PNG_OCR_MAX_DIM:
        return None

    expected_pages = len(text_data)
    if len(data.get("pdf_ocr", [])) != expected_pages:
        return None
    if len(data.get("png_ocr", [])) != expected_pages:
        return None

    return {
        "hash": file_hash,
        "pdf_ocr": data.get("pdf_ocr", []),
        "png_ocr": data.get("png_ocr", []),
        "pdf_filename": data.get("pdf_filename"),
        "pdf_path": data.get("pdf_path"),
    }

def save_ocr_cache(file_hash: str, pdf_path, pdf_filename, pdf_ocr_items_list, png_ocr_items_list):
    cache_path = cache_path_for_hash(file_hash)
    data = {
        "params": {
            "render_dpi": RENDER_DPI,
            "png_ocr_dpi": PNG_OCR_DPI,
            "png_max_dim": PNG_OCR_MAX_DIM,
        },
        "pdf_filename": pdf_filename,
        "pdf_path": pdf_path,
        "pdf_ocr": pdf_ocr_items_list,
        "png_ocr": png_ocr_items_list,
    }
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return file_hash

def levenshtein_distance(seq_a, seq_b):
    if seq_a == seq_b:
        return 0
    if not seq_a:
        return len(seq_b)
    if not seq_b:
        return len(seq_a)

    prev_row = list(range(len(seq_b) + 1))
    for i, a in enumerate(seq_a, start=1):
        cur_row = [i]
        for j, b in enumerate(seq_b, start=1):
            cost = 0 if a == b else 1
            cur_row.append(
                min(
                    prev_row[j] + 1,
                    cur_row[j - 1] + 1,
                    prev_row[j - 1] + cost,
                )
            )
        prev_row = cur_row
    return prev_row[-1]

def calc_cer(gt_text: str, ocr_text: str):
    gt_norm = normalize_text(gt_text)
    ocr_norm = normalize_text(ocr_text)
    if not gt_norm:
        return 0.0
    dist = levenshtein_distance(gt_norm, ocr_norm)
    return (dist / max(len(gt_norm), 1)) * 100.0

def calc_wer(gt_text: str, ocr_text: str):
    gt_norm = normalize_text_for_wer(gt_text)
    ocr_norm = normalize_text_for_wer(ocr_text)
    if not gt_norm:
        return 0.0
    gt_tokens = gt_norm.split(" ") if " " in gt_norm else list(gt_norm)
    ocr_tokens = ocr_norm.split(" ") if " " in ocr_norm else list(ocr_norm)
    dist = levenshtein_distance(gt_tokens, ocr_tokens)
    return (dist / max(len(gt_tokens), 1)) * 100.0

def ocr_items_to_text(ocr_items):
    if not ocr_items:
        return ""
    texts = [item.get("text", "") for item in ocr_items if item.get("text")]
    return " ".join(texts)

def render_page_image_bytes(pdf_path, page_index):
    doc = fitz.open(pdf_path)
    try:
        if page_index < 0 or page_index >= doc.page_count:
            raise ValueError("ページが存在しません。")
        page = doc.load_page(page_index)
        zoom = RENDER_DPI / 72
        matrix = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()

def render_page_image_bytes_with_size(pdf_path, page_index, dpi):
    doc = fitz.open(pdf_path)
    try:
        if page_index < 0 or page_index >= doc.page_count:
            raise ValueError("ページが存在しません。")
        page = doc.load_page(page_index)
        zoom = dpi / 72
        matrix = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        return pix.tobytes("png"), pix.width, pix.height
    finally:
        doc.close()

def render_page_png_path(pdf_path, page_index, dpi, output_dir, base_name):
    doc = fitz.open(pdf_path)
    try:
        if page_index < 0 or page_index >= doc.page_count:
            raise ValueError("ページが存在しません。")
        page = doc.load_page(page_index)
        zoom = dpi / 72
        matrix = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        output_name = f"{base_name}.p{page_index + 1}.{dpi}dpi.png"
        output_path = os.path.join(output_dir, output_name)
        pix.save(output_path)
        return output_path, output_name, pix.width, pix.height
    finally:
        doc.close()

def choose_png_ocr_dpi(page_width_px, page_height_px):
    if page_width_px <= 0 or page_height_px <= 0:
        return PNG_OCR_DPI
    max_dim = max(page_width_px, page_height_px)
    if max_dim <= PNG_OCR_MAX_DIM:
        return PNG_OCR_DPI
    scale = PNG_OCR_MAX_DIM / max_dim
    return max(72, int(PNG_OCR_DPI * scale))

def assign_points_to_rects_sweepline(points, rects):
    """
    平面走査（x昇順）＋y0でソートされたアクティブ集合で点を矩形に割り当てる
    points: [{"x": float, "y": float}, ...]
    rects: [{"x0": float, "y0": float, "x1": float, "y1": float}, ...]
    returns: list[int|None] rect index for each point
    """
    events = []
    for i, rect in enumerate(rects):
        events.append((rect["x0"], 0, i))  # add
        events.append((rect["x1"], 2, i))  # remove

    for i, pt in enumerate(points):
        events.append((pt["x"], 1, i))  # query

    events.sort(key=lambda e: (e[0], e[1]))

    active = []
    rect_id_to_entry = {}
    results = [None] * len(points)

    import bisect

    for _, etype, idx in events:
        if etype == 0:
            rect = rects[idx]
            entry = (rect["y0"], idx, rect["y1"])
            pos = bisect.bisect_left(active, entry)
            active.insert(pos, entry)
            rect_id_to_entry[idx] = entry
        elif etype == 2:
            entry = rect_id_to_entry.pop(idx, None)
            if entry is None:
                continue
            pos = bisect.bisect_left(active, entry)
            if pos < len(active) and active[pos] == entry:
                active.pop(pos)
        else:
            pt = points[idx]
            y = pt["y"]
            probe = (y, float("inf"), float("inf"))
            pos = bisect.bisect_right(active, probe) - 1
            if pos >= 0:
                y0, rect_id, y1 = active[pos]
                if y0 <= y < y1:
                    results[idx] = rect_id

    return results

def compare_digital_chars_to_ocr(digital_chars, ocr_rects, ocr_texts):
    points = []
    for ch in digital_chars:
        points.append(
            {
                "x": ch.get("center_x_px", 0),
                "y": ch.get("center_y_px", 0),
            }
        )

    assignments = assign_points_to_rects_sweepline(points, ocr_rects)
    total = 0
    detected = 0
    assigned = 0

    for idx, ch in enumerate(digital_chars):
        norm = normalize_text(ch.get("text", ""))
        if not norm:
            continue
        total += 1
        rect_id = assignments[idx]
        if rect_id is None:
            continue
        assigned += 1
        rect_text = ocr_texts[rect_id] if rect_id < len(ocr_texts) else ""
        if norm and rect_text and norm == rect_text:
            detected += 1

    rate = (detected / total * 100) if total > 0 else 0
    return {
        "total": total,
        "detected": detected,
        "assigned": assigned,
        "rate": rate,
    }

def build_image_text_report(page_index, digital_chars, pdf_rects, png_rects):
    points = [{"x": ch.get("center_x_px", 0), "y": ch.get("center_y_px", 0)} for ch in digital_chars]
    pdf_assign = assign_points_to_rects_sweepline(points, pdf_rects)
    png_assign = assign_points_to_rects_sweepline(points, png_rects)

    pdf_used = set([r for r in pdf_assign if r is not None])
    png_used = set([r for r in png_assign if r is not None])

    pdf_unmatched = []
    for idx, rect in enumerate(pdf_rects):
        if idx in pdf_used:
            continue
        pdf_unmatched.append(rect)

    png_unmatched = []
    for idx, rect in enumerate(png_rects):
        if idx in png_used:
            continue
        png_unmatched.append(rect)

    def center(rect):
        return ((rect["x0"] + rect["x1"]) / 2, (rect["y0"] + rect["y1"]) / 2)

    groups = []
    used_png = set()
    threshold = 20.0

    for p_rect in pdf_unmatched:
        pcx, pcy = center(p_rect)
        best = None
        best_dist = None
        for j, n_rect in enumerate(png_unmatched):
            if j in used_png:
                continue
            ncx, ncy = center(n_rect)
            dist = math.hypot(pcx - ncx, pcy - ncy)
            if dist <= threshold and (best_dist is None or dist < best_dist):
                best_dist = dist
                best = j
        if best is not None:
            used_png.add(best)
            n_rect = png_unmatched[best]
            groups.append(
                {
                    "page": page_index + 1,
                    "x": round(pcx, 2),
                    "y": round(pcy, 2),
                    "pdf_text": p_rect.get("text_raw", ""),
                    "png_text": n_rect.get("text_raw", ""),
                }
            )
        else:
            groups.append(
                {
                    "page": page_index + 1,
                    "x": round(pcx, 2),
                    "y": round(pcy, 2),
                    "pdf_text": p_rect.get("text_raw", ""),
                    "png_text": "",
                }
            )

    for j, n_rect in enumerate(png_unmatched):
        if j in used_png:
            continue
        ncx, ncy = center(n_rect)
        groups.append(
            {
                "page": page_index + 1,
                "x": round(ncx, 2),
                "y": round(ncy, 2),
                "pdf_text": "",
                "png_text": n_rect.get("text_raw", ""),
            }
        )

    return groups

def get_pdf_page_ocr_items(pdf_path):
    doc = fitz.open(pdf_path)
    try:
        page_count = doc.page_count
    finally:
        doc.close()

    items = []
    for page_index in range(page_count):
        image_bytes, img_w, img_h = render_page_image_bytes_with_size(pdf_path, page_index, RENDER_DPI)
        page_items = get_ocr_symbols_with_coordinates(image_bytes) or []
        items.append(
            {
                "items": page_items,
                "img_w": img_w,
                "img_h": img_h,
            }
        )
    return items

def get_png_page_ocr_items_list(pdf_path, text_data, base_name):
    items = []
    for page_index, page_info in enumerate(text_data):
        page_width_px = page_info.get("page_width_px", 0) or 0
        page_height_px = page_info.get("page_height_px", 0) or 0
        png_ocr_dpi = choose_png_ocr_dpi(page_width_px, page_height_px)

        png_path, png_name, png_img_w, png_img_h = render_page_png_path(
            pdf_path,
            page_index,
            png_ocr_dpi,
            app.config['UPLOAD_FOLDER'],
            secure_filename(base_name),
        )
        with open(png_path, "rb") as f:
            png_bytes = f.read()
        try:
            png_ocr_items = get_ocr_symbols_with_coordinates(png_bytes) or []
        except Exception:
            app.logger.exception("PNG OCR failed page=%s", page_index + 1)
            png_ocr_items = []

        if not png_ocr_items:
            app.logger.warning(
                "PNG OCR empty page=%s size=(%s,%s) page_px=(%s,%s) dpi=%s",
                page_index + 1,
                png_img_w,
                png_img_h,
                page_width_px,
                page_height_px,
                png_ocr_dpi,
            )

        items.append(
            {
                "items": png_ocr_items,
                "img_w": png_img_w,
                "img_h": png_img_h,
                "dpi": png_ocr_dpi,
                "png_name": png_name,
            }
        )
    return items

def compare_digital_and_ocr(text_data, pdf_ocr_items_list):
    comparison_pages = []
    total_chars = 0
    detected_chars = 0

    for idx, page_info in enumerate(text_data):
        page_num = page_info.get("page", 0)
        digital_chars = page_info.get("chars", [])
        missing_boxes = []

        ocr_entry = pdf_ocr_items_list[idx] if idx < len(pdf_ocr_items_list) else {}
        ocr_items = ocr_entry.get("items", []) if ocr_entry else []
        img_w = ocr_entry.get("img_w", 0) if ocr_entry else 0
        img_h = ocr_entry.get("img_h", 0) if ocr_entry else 0

        page_width_px = page_info.get("page_width_px", 0) or 0
        page_height_px = page_info.get("page_height_px", 0) or 0
        scale_x = (page_width_px / img_w) if img_w else (TEXT_DPI / RENDER_DPI)
        scale_y = (page_height_px / img_h) if img_h else (TEXT_DPI / RENDER_DPI)
        ocr_rects = []
        ocr_texts = []
        for item in ocr_items:
            ocr_rects.append(
                {
                    "x0": item.get("x_min", 0) * scale_x,
                    "y0": item.get("y_min", 0) * scale_y,
                    "x1": item.get("x_max", 0) * scale_x,
                    "y1": item.get("y_max", 0) * scale_y,
                }
            )
            ocr_texts.append(normalize_text(item.get("text", "")))

        assignments = assign_points_to_rects_sweepline(
            [{"x": ch.get("center_x_px", 0), "y": ch.get("center_y_px", 0)} for ch in digital_chars],
            ocr_rects
        )
        page_total = 0
        page_detected = 0

        for idx, ch in enumerate(digital_chars):
            norm = normalize_text(ch.get("text", ""))
            if not norm:
                continue
            page_total += 1
            rect_id = assignments[idx]
            if rect_id is not None:
                rect_text = ocr_texts[rect_id] if rect_id < len(ocr_texts) else ""
                if norm and rect_text and norm in rect_text:
                    page_detected += 1
                    continue

            # 矩形に入っていない、または矩形内テキストに存在しない
            rect_text = ""
            if rect_id is not None and rect_id < len(ocr_texts):
                rect_text = ocr_texts[rect_id]
            missing_boxes.append(
                {
                    "text": ch.get("text", ""),
                    "ocr_text": rect_text,
                    "x0_px": ch.get("x0_px", 0),
                    "x1_px": ch.get("x1_px", 0),
                    "top_px": ch.get("top_px", 0),
                    "bottom_px": ch.get("bottom_px", 0),
                }
            )

        page_rate = (page_detected / page_total * 100) if page_total > 0 else 0
        total_chars += page_total
        detected_chars += page_detected

        comparison_pages.append(
            {
                "page": page_num,
                "total_words": page_total,
                "detected_words": page_detected,
                "rate": page_rate,
                "missing_boxes": missing_boxes,
            }
        )

    overall_rate = (detected_chars / total_chars * 100) if total_chars > 0 else 0
    return {
        "overall_rate": overall_rate,
        "total_words": total_chars,
        "detected_words": detected_chars,
        "pages": comparison_pages,
    }

def compare_pdf_ocr_and_png_ocr(pdf_path, base_name, text_data, pdf_ocr_items_list, png_ocr_items_list):
    comparison_pages = []
    doc = fitz.open(pdf_path)
    try:
        page_count = doc.page_count
    finally:
        doc.close()

    total_pdf = 0
    total_png = 0
    total_matched = 0
    total_pdf_cer = 0.0
    total_pdf_wer = 0.0
    total_png_cer = 0.0
    total_png_wer = 0.0
    total_pdf_detected = 0
    total_png_detected = 0
    total_digital = 0
    image_text_groups = []

    for page_index in range(page_count):
        page_info = text_data[page_index] if page_index < len(text_data) else {}
        gt_text = page_info.get("text", "") if page_info else ""
        digital_chars = page_info.get("chars", []) if page_info else []
        page_width_px = page_info.get("page_width_px", 0) or 0
        page_height_px = page_info.get("page_height_px", 0) or 0

        pdf_entry = pdf_ocr_items_list[page_index] if page_index < len(pdf_ocr_items_list) else {}
        pdf_ocr_items = pdf_entry.get("items", []) if pdf_entry else []
        pdf_img_w = pdf_entry.get("img_w", 0) if pdf_entry else 0
        pdf_img_h = pdf_entry.get("img_h", 0) if pdf_entry else 0

        png_entry = png_ocr_items_list[page_index] if page_index < len(png_ocr_items_list) else {}
        png_ocr_items = png_entry.get("items", []) if png_entry else []
        png_img_w = png_entry.get("img_w", 0) if png_entry else 0
        png_img_h = png_entry.get("img_h", 0) if png_entry else 0
        png_ocr_dpi = png_entry.get("dpi", PNG_OCR_DPI) if png_entry else PNG_OCR_DPI
        png_name = png_entry.get("png_name", "") if png_entry else ""

        if not png_ocr_items:
            app.logger.warning(
                "PNG OCR empty page=%s size=(%s,%s) page_px=(%s,%s) dpi=%s",
                page_index + 1,
                png_img_w,
                png_img_h,
                page_width_px,
                page_height_px,
                png_ocr_dpi,
            )

        pdf_ocr_text = ocr_items_to_text(pdf_ocr_items)
        png_ocr_text = ocr_items_to_text(png_ocr_items)
        pdf_cer = calc_cer(gt_text, pdf_ocr_text)
        pdf_wer = calc_wer(gt_text, pdf_ocr_text)
        png_cer = calc_cer(gt_text, png_ocr_text)
        png_wer = calc_wer(gt_text, png_ocr_text)

        pdf_scale_x = (page_width_px / pdf_img_w) if pdf_img_w else (TEXT_DPI / RENDER_DPI)
        pdf_scale_y = (page_height_px / pdf_img_h) if pdf_img_h else (TEXT_DPI / RENDER_DPI)
        png_scale_x = (page_width_px / png_img_w) if png_img_w else (TEXT_DPI / png_ocr_dpi)
        png_scale_y = (page_height_px / png_img_h) if png_img_h else (TEXT_DPI / png_ocr_dpi)

        pdf_rects = []
        for item in pdf_ocr_items:
            raw_text = item.get("text", "")
            text_norm = normalize_text(raw_text)
            if not text_norm:
                continue
            pdf_rects.append(
                {
                    "text_norm": text_norm,
                    "text_raw": raw_text,
                    "x0": item.get("x_min", 0) * pdf_scale_x,
                    "y0": item.get("y_min", 0) * pdf_scale_y,
                    "x1": item.get("x_max", 0) * pdf_scale_x,
                    "y1": item.get("y_max", 0) * pdf_scale_y,
                }
            )

        png_rects = []
        for item in png_ocr_items:
            raw_text = item.get("text", "")
            text_norm = normalize_text(raw_text)
            if not text_norm:
                continue
            png_rects.append(
                {
                    "text_norm": text_norm,
                    "text_raw": raw_text,
                    "x0": item.get("x_min", 0) * png_scale_x,
                    "y0": item.get("y_min", 0) * png_scale_y,
                    "x1": item.get("x_max", 0) * png_scale_x,
                    "y1": item.get("y_max", 0) * png_scale_y,
                }
            )

        if not png_rects and png_ocr_items:
            app.logger.warning(
                "PNG OCR items exist but all normalized empty page=%s raw_count=%s",
                page_index + 1,
                len(png_ocr_items),
            )

        pdf_detect = compare_digital_chars_to_ocr(digital_chars, pdf_rects, [r["text_norm"] for r in pdf_rects])
        png_detect = compare_digital_chars_to_ocr(digital_chars, png_rects, [r["text_norm"] for r in png_rects])

        if png_detect["total"] > 0 and png_detect["detected"] == 0:
            app.logger.warning(
                "PNG detect=0 page=%s digital=%s assigned=%s png_rects=%s size=(%s,%s) page_px=(%s,%s)",
                page_index + 1,
                png_detect["total"],
                png_detect["assigned"],
                len(png_rects),
                png_img_w,
                png_img_h,
                page_width_px,
                page_height_px,
            )
        image_text_groups.extend(build_image_text_report(page_index, digital_chars, pdf_rects, png_rects))

        points = []
        for rect in pdf_rects:
            points.append(
                {
                    "x": (rect["x0"] + rect["x1"]) / 2,
                    "y": (rect["y0"] + rect["y1"]) / 2,
                }
            )

        assignments = assign_points_to_rects_sweepline(points, png_rects)
        used_png = set()
        diff_boxes = []
        matched = 0

        for idx, rect in enumerate(pdf_rects):
            rect_id = assignments[idx] if idx < len(assignments) else None
            if rect_id is None:
                diff_boxes.append(
                    {
                        "x0_px": rect["x0"],
                        "x1_px": rect["x1"],
                        "top_px": rect["y0"],
                        "bottom_px": rect["y1"],
                        "pdf_text": rect.get("text_raw", ""),
                        "png_text": "",
                        "reason": "PNGに存在しない",
                    }
                )
                continue
            used_png.add(rect_id)
            png_text_norm = png_rects[rect_id]["text_norm"] if rect_id < len(png_rects) else ""
            if rect["text_norm"] != png_text_norm:
                diff_boxes.append(
                    {
                        "x0_px": rect["x0"],
                        "x1_px": rect["x1"],
                        "top_px": rect["y0"],
                        "bottom_px": rect["y1"],
                        "pdf_text": rect.get("text_raw", ""),
                        "png_text": png_rects[rect_id].get("text_raw", "") if rect_id < len(png_rects) else "",
                        "reason": "文字が異なる",
                    }
                )
            else:
                matched += 1

        for rect_id, rect in enumerate(png_rects):
            if rect_id in used_png:
                continue
            diff_boxes.append(
                {
                    "x0_px": rect["x0"],
                    "x1_px": rect["x1"],
                    "top_px": rect["y0"],
                    "bottom_px": rect["y1"],
                    "pdf_text": "",
                    "png_text": rect.get("text_raw", ""),
                    "reason": "PDFに存在しない",
                }
            )

        page_total_pdf = len(pdf_rects)
        page_total_png = len(png_rects)
        page_rate = (matched / page_total_pdf * 100) if page_total_pdf > 0 else 0

        total_pdf += page_total_pdf
        total_png += page_total_png
        total_matched += matched
        total_pdf_cer += pdf_cer
        total_pdf_wer += pdf_wer
        total_png_cer += png_cer
        total_png_wer += png_wer
        total_pdf_detected += pdf_detect["detected"]
        total_png_detected += png_detect["detected"]
        total_digital += pdf_detect["total"]

        comparison_pages.append(
            {
                "page": page_index + 1,
                "png_filename": png_name,
                "diff_boxes": diff_boxes,
                "total_pdf": page_total_pdf,
                "total_png": page_total_png,
                "matched": matched,
                "match_rate": page_rate,
                "pdf_ocr_cer": pdf_cer,
                "pdf_ocr_wer": pdf_wer,
                "png_ocr_cer": png_cer,
                "png_ocr_wer": png_wer,
                "pdf_detected": pdf_detect["detected"],
                "png_detected": png_detect["detected"],
                "digital_total": pdf_detect["total"],
                "pdf_detect_rate": pdf_detect["rate"],
                "png_detect_rate": png_detect["rate"],
            }
        )

    overall_rate = (total_matched / total_pdf * 100) if total_pdf > 0 else 0
    avg_pdf_cer = total_pdf_cer / page_count if page_count > 0 else 0.0
    avg_pdf_wer = total_pdf_wer / page_count if page_count > 0 else 0.0
    avg_png_cer = total_png_cer / page_count if page_count > 0 else 0.0
    avg_png_wer = total_png_wer / page_count if page_count > 0 else 0.0
    pdf_detect_rate = (total_pdf_detected / total_digital * 100) if total_digital > 0 else 0
    png_detect_rate = (total_png_detected / total_digital * 100) if total_digital > 0 else 0
    return {
        "png_dpi": PNG_DPI,
        "total_pdf": total_pdf,
        "total_png": total_png,
        "matched": total_matched,
        "overall_match_rate": overall_rate,
        "pdf_ocr_cer": avg_pdf_cer,
        "pdf_ocr_wer": avg_pdf_wer,
        "png_ocr_cer": avg_png_cer,
        "png_ocr_wer": avg_png_wer,
        "digital_total": total_digital,
        "pdf_detected": total_pdf_detected,
        "png_detected": total_png_detected,
        "pdf_detect_rate": pdf_detect_rate,
        "png_detect_rate": png_detect_rate,
        "image_text_groups": image_text_groups,
        "pages": comparison_pages,
    }

def extract_text_from_pdf(filepath):
    """PDFからテキストと位置情報を抽出（座標はピクセル単位に変換）"""
    text_data = []
    DPI = TEXT_DPI  # 標準的なDPI（1ポイント = 1ピクセル）
    
    with pdfplumber.open(filepath) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            # テキストと位置情報を取得
            words = page.extract_words()
            chars = page.chars or []
            page_text = page.extract_text()
            
            # 座標をポイントからピクセルに変換
            words_px = []
            for word in words:
                word_px = word.copy()
                # 座標をピクセルに変換
                word_px['x0_px'] = points_to_pixels(word.get('x0', 0), DPI)
                word_px['y0_px'] = points_to_pixels(word.get('y0', 0), DPI)
                word_px['x1_px'] = points_to_pixels(word.get('x1', 0), DPI)
                word_px['y1_px'] = points_to_pixels(word.get('y1', 0), DPI)
                word_px['top_px'] = points_to_pixels(word.get('top', 0), DPI)
                word_px['bottom_px'] = points_to_pixels(word.get('bottom', 0), DPI)
                # 元のポイント座標も保持
                words_px.append(word_px)

            # 文字単位の座標もピクセルに変換（日本語の正確なハイライト用）
            chars_px = []
            for ch in chars:
                ch_px = {
                    'text': ch.get('text', ''),
                    'x0_px': points_to_pixels(ch.get('x0', 0), DPI),
                    'x1_px': points_to_pixels(ch.get('x1', 0), DPI),
                    'top_px': points_to_pixels(ch.get('top', 0), DPI),
                    'bottom_px': points_to_pixels(ch.get('bottom', 0), DPI),
                    'center_x_px': (points_to_pixels(ch.get('x0', 0), DPI) + points_to_pixels(ch.get('x1', 0), DPI)) / 2,
                    'center_y_px': (points_to_pixels(ch.get('top', 0), DPI) + points_to_pixels(ch.get('bottom', 0), DPI)) / 2
                }
                chars_px.append(ch_px)
            
            # ページサイズもピクセルで取得
            page_width_px = points_to_pixels(page.width, DPI)
            page_height_px = points_to_pixels(page.height, DPI)
            
            text_data.append({
                'page': page_num,
                'text': page_text or '',
                'words': words_px,  # ピクセル座標を含む単語情報
                'chars': chars_px,  # ピクセル座標を含む文字情報
                'page_width_px': page_width_px,
                'page_height_px': page_height_px,
                'page_width_pt': page.width,  # 元のポイント座標も保持
                'page_height_pt': page.height
            })
    
    return text_data

def write_image_text_report(image_text_groups, output_dir, base_name):
    output_name = f"{secure_filename(base_name)}.image_texts.{timestamp_str()}.txt"
    output_path = os.path.join(output_dir, output_name)
    lines = build_image_text_report_lines(image_text_groups)
    with open(output_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    return output_name

def build_image_text_report_lines(image_text_groups):
    lines = []
    current_page = None
    for item in image_text_groups:
        if item["page"] != current_page:
            current_page = item["page"]
            lines.append(f"\n# Page {current_page}\n")
        location = f"x={item['x']}, y={item['y']}"
        pdf_text = item.get("pdf_text", "")
        png_text = item.get("png_text", "")
        lines.append(f"- {location} | PDF: {pdf_text or '(none)'} | PNG: {png_text or '(none)'}\n")
    return lines

def write_combined_image_text_report(grouped_reports, output_dir):
    output_name = f"image_texts.all.{timestamp_str()}.txt"
    output_path = os.path.join(output_dir, output_name)
    with open(output_path, "w", encoding="utf-8") as f:
        for report in grouped_reports:
            f.write(f"\n## File: {report['filename']}\n")
            for item in report["groups"]:
                f.write(item)
            f.write("\n")
    return output_name

def write_summary_csv(rows, output_dir):
    output_name = f"summary.{timestamp_str()}.csv"
    output_path = os.path.join(output_dir, output_name)
    with open(output_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "ファイル番号",
            "PDF: 文字誤り率",
            "PNG: 文字誤り率",
            "PDF: 単語誤り率",
            "PNG: 単語誤り率",
            "PDF: 精度",
            "PNG: 精度",
        ])
        for row in rows:
            writer.writerow(row)
    return output_name

def process_uploaded_file(file_storage):
    original_filename = secure_filename(file_storage.filename)
    original_path = os.path.join(app.config['UPLOAD_FOLDER'], original_filename)
    file_storage.save(original_path)

    source_hash = file_sha256(original_path)
    pdf_path, pdf_filename = ensure_pdf(original_path, original_filename)
    text_data = extract_text_from_pdf(pdf_path)

    cached = load_ocr_cache(source_hash, text_data)
    if cached:
        app.logger.info("OCR cache hit file=%s", cached["hash"])
        pdf_ocr_items_list = cached["pdf_ocr"]
        png_ocr_items_list = cached["png_ocr"]
        cached_pdf_path = cached.get("pdf_path")
        cached_pdf_filename = cached.get("pdf_filename")
        if cached_pdf_path and os.path.exists(cached_pdf_path):
            pdf_path = cached_pdf_path
        if cached_pdf_filename:
            pdf_filename = cached_pdf_filename
    else:
        app.logger.info("OCR cache miss file=%s", source_hash)
        pdf_ocr_items_list = get_pdf_page_ocr_items(pdf_path)
        png_ocr_items_list = get_png_page_ocr_items_list(pdf_path, text_data, pdf_filename)
        save_ocr_cache(source_hash, pdf_path, pdf_filename, pdf_ocr_items_list, png_ocr_items_list)

    ocr_compare = compare_digital_and_ocr(text_data, pdf_ocr_items_list)
    ocr_diff = compare_pdf_ocr_and_png_ocr(
        pdf_path,
        pdf_filename,
        text_data,
        pdf_ocr_items_list,
        png_ocr_items_list,
    )
    report_filename = write_image_text_report(
        ocr_diff.get("image_text_groups", []),
        app.config['UPLOAD_FOLDER'],
        original_filename,
    )

    return {
        'success': True,
        'filename': pdf_filename,
        'pdf_filename': pdf_filename,
        'original_filename': original_filename,
        'text_data': text_data,
        'ocr_compare': ocr_compare,
        'ocr_diff': ocr_diff,
        'image_text_report': report_filename,
        'render_dpi': RENDER_DPI,
        'text_dpi': TEXT_DPI
    }

@app.route('/search', methods=['POST'])
def search_text():
    data = request.json
    search_term = data.get('search_term', '')
    text_data = data.get('text_data', [])
    
    if not search_term:
        return jsonify({'error': '検索文字列が指定されていません'}), 400
    
    results = []
    
    for page_data in text_data:
        page_num = page_data['page']
        text = page_data['text']
        
        # テキスト内で検索（大文字小文字を区別しない）
        if search_term.lower() in text.lower():
            # 単語の位置情報を使って正確な位置を特定
            matches = []
            search_lower = search_term.lower()
            text_lower = text.lower()
            
            start = 0
            while True:
                pos = text_lower.find(search_lower, start)
                if pos == -1:
                    break
                
                # 位置情報から座標を取得（簡易版）
                matches.append({
                    'position': pos,
                    'length': len(search_term)
                })
                start = pos + 1
            
            if matches:
                results.append({
                    'page': page_num,
                    'matches': matches,
                    'count': len(matches)
                })
    
    return jsonify({
        'success': True,
        'results': results,
        'total_matches': sum(r['count'] for r in results),
    })

@app.route('/pdf/<filename>')
def serve_pdf(filename):
    """PDFファイルを配信"""
    return send_from_directory(UPLOAD_FOLDER, filename)

@app.route('/download/<filename>')
def download_file(filename):
    return send_from_directory(UPLOAD_FOLDER, filename, as_attachment=True)

@app.route('/render/<filename>/<int:page_num>.png')
def render_page(filename, page_num):
    """PDFページを画像としてレンダリング"""
    filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    if not os.path.exists(filepath):
        return jsonify({'error': 'ファイルが見つかりません'}), 404

    try:
        doc = fitz.open(filepath)
        if page_num < 1 or page_num > doc.page_count:
            return jsonify({'error': 'ページが存在しません'}), 404

        page = doc.load_page(page_num - 1)
        zoom = RENDER_DPI / 72
        matrix = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=matrix, alpha=False)

        output_name = f"{secure_filename(filename)}.{page_num}.png"
        output_path = os.path.join(app.config['UPLOAD_FOLDER'], output_name)
        pix.save(output_path)
        doc.close()

        return send_from_directory(app.config['UPLOAD_FOLDER'], output_name)
    except Exception as e:
        return jsonify({'error': f'ページのレンダリングに失敗しました: {str(e)}'}), 500

@app.route('/')
def index():
    return send_from_directory('.', 'index.html')

if __name__ == '__main__':
    app.run(debug=True, port=5000)
