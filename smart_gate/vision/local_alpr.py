"""
ALPR lokal (offline) di Mini PC: YOLOv8n / YOLO26n (deteksi plat) + OCR baca teks, semuanya format ONNX.
OCR dipilih lewat config.ALPR_OCR: "FASTPLATE" (pustaka fast-plate-ocr, model pretrained hub / FPO_MODEL_DIR)
atau "PADDLE" (PP-OCRv5 rec). FASTPLATE yang gagal dimuat otomatis jatuh ke PP-OCRv5.

Hanya butuh onnxruntime ATAU openvino + OpenCV + numpy (tanpa PyTorch / PaddlePaddle), sehingga jalan di
Python versi baru (PaddlePaddle belum punya wheel untuk Python 3.14). Runtime dipilih lewat config.ALPR_RUNTIME;
OpenVINO biasanya lebih cepat di CPU Intel (mis. Celeron mini PC) dan membaca file .onnx yang sama.
Ukuran input YOLO dibaca dari file .onnx, jadi model yang diekspor ulang di 416/320 langsung terpakai.
File detektor dipilih lewat config.ALPR_DET_FILE (default plate_det.onnx; mis. plate_det_416.onnx).

File detektor dilatih di notebook alpr_model/new/train_yolo26n_roboflow.ipynb, diekspor ke ONNX,
lalu disalin ke folder config.ALPR_MODEL_DIR:
    plate_det.onnx       YOLO26n hasil fine-tune, 1 kelas: plate
    plate_rec.onnx       PaddleOCR en_PP-OCRv5_mobile_rec           (hanya wajib untuk ALPR_OCR = "PADDLE")
    plate_rec_dict.txt   daftar karakter model OCR (satu per baris) (hanya wajib untuk ALPR_OCR = "PADDLE")

Seluruh pembacaan plat berjalan di Mini PC, tidak ada layanan cloud.
Logika teks plat (clean / fix_plate / crop_main_line) harus sama dengan plate_utils.py di notebook.
"""

import math
import os
import re
import time

import cv2
import numpy as np

import config
import smart_gate


# ── Teks plat Indonesia (salinan plate_utils.py di notebook) ─────────────
LETTER_FIX = {'0': 'O', '1': 'I', '2': 'Z', '4': 'A', '5': 'S', '6': 'G', '7': 'T', '8': 'B'}
DIGIT_FIX = {'O': '0', 'D': '0', 'Q': '0', 'U': '0', 'I': '1', 'L': '1', 'J': '1',
             'Z': '2', 'A': '4', 'S': '5', 'G': '6', 'T': '7', 'B': '8'}
PATTERN = re.compile(r'^([A-Z]{1,2})([0-9]{1,4})([A-Z]{0,3})$')
REGION_CODES = set('A B D E F G H K L M N P R S T W Z'.split()) | set(
    'AA AB AD AE AG BA BB BD BE BG BH BK BL BM BN BP DA DB DC DD DE DG DH DK DL DM DN DR DS DT '
    'EA EB ED KB KH KT KU PA PB'.split())
SLASHED_O = str.maketrans({'Ø': 'O', 'ø': 'O'})


def clean(text):
    """Huruf kapital, O bergaris miring (Ø) -> huruf O, buang semua selain A-Z dan 0-9."""
    return re.sub(r'[^A-Z0-9]', '', str(text).translate(SLASHED_O).upper())


def fix_plate(text):
    """Cari pembagian [huruf 1-2][angka 1-4][huruf 0-3] dengan koreksi karakter paling sedikit.
    Mengembalikan string tanpa spasi (mis. 'B1234XYZ') atau None bila tidak bisa dibentuk."""
    s = clean(text)
    if len(s) > 9 and s[-4:].isdigit():        # sisa baris masa berlaku (MM.YY) ikut terbaca
        s = s[:-4]
    best = None
    for a in (1, 2):
        for b in range(1, 5):
            c = len(s) - a - b
            if c < 0 or c > 3:
                continue
            out, cost, ok = [], 0, True
            for i, ch in enumerate(s):
                if i < a or i >= a + b:          # posisi huruf
                    if ch.isalpha():
                        out.append(ch)
                    elif ch in LETTER_FIX:
                        out.append(LETTER_FIX[ch]); cost += 1
                    else:
                        ok = False; break
                else:                             # posisi angka
                    if ch.isdigit():
                        out.append(ch)
                    elif ch in DIGIT_FIX:
                        out.append(DIGIT_FIX[ch]); cost += 1
                    else:
                        ok = False; break
            if ok:
                if ''.join(out[:a]) not in REGION_CODES:
                    cost += 2                     # kode wilayah tidak dikenal
                key = (cost, -b)
                if best is None or key < best[0]:
                    best = (key, ''.join(out))
    return best[1] if best else None


def format_plate(plate):
    """'B1234XYZ' -> 'B 1234 XYZ'"""
    m = PATTERN.match(plate or '')
    return ' '.join(g for g in m.groups() if g) if m else (plate or '')


def crop_main_line(crop):
    """Ambil baris nomor utama; buang baris masa berlaku (MM.YY) HANYA bila terpisah jelas."""
    h, w = crop.shape[:2]
    if h < 16 or w < 16:
        return crop
    x0, x1 = int(w * 0.08), int(w * 0.92)
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    g = g[:, x0:x1]
    _, b = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if b.mean() > 127:                       # plat putih teks hitam -> balik agar teks = putih
        b = 255 - b
    prof = (b > 0).mean(axis=1)
    prof[prof > 0.80] = 0                    # garis bingkai plat (hampir penuh) bukan teks
    on = prof > max(0.04, prof.max() * 0.15)
    bands, start = [], None
    for y, v in enumerate(np.append(on, False)):
        if v and start is None:
            start = y
        elif not v and start is not None:
            if y - start >= 2:
                bands.append((start, y))
            start = None
    if len(bands) < 2:
        return crop
    main = max(bands, key=lambda t: t[1] - t[0])
    mh = main[1] - main[0]
    below = [t for t in bands if t[0] >= main[1]]
    if mh < h * 0.22 or not below:
        return crop
    date = below[0]
    if (date[1] - date[0]) > mh * 0.75:      # pita di bawah sama besar -> bukan baris tanggal
        return crop
    cut = (main[1] + date[0]) // 2
    top = max(0, main[0] - int(mh * 0.25))
    return crop[top:cut]


def crop_plate(img, x1, y1, x2, y2, mx=0.04, my=0.10):
    """Potong plat dengan sedikit margin (sama seperti notebook)."""
    h, w = img.shape[:2]
    bw, bh = x2 - x1, y2 - y1
    return img[int(max(0, y1 - bh * my)):int(min(h, y2 + bh * my)),
               int(max(0, x1 - bw * mx)):int(min(w, x2 + bw * mx))]


# ── Model ONNX ───────────────────────────────────────────────────────────
class PlateDetector:
    """YOLO ONNX detektor plat. Format keluaran dikenali otomatis:
    YOLOv8n  [1, 4+1, N]  cx, cy, w, h, skor  -> disaring + NMS di sini
    YOLO26n  [1, 300, 6]  x1, y1, x2, y2, skor, kelas (end-to-end, tanpa NMS)"""

    def __init__(self, sess, conf=0.5, iou=0.45):
        self.sess = sess
        self.input_name = sess.get_inputs()[0].name
        shape = sess.get_inputs()[0].shape            # [1, 3, 640, 640]
        self.size = int(shape[2]) if isinstance(shape[2], int) else 640
        self.conf, self.iou = conf, iou

    def detect(self, img):
        h, w = img.shape[:2]
        r = min(self.size / h, self.size / w)
        nw, nh = int(round(w * r)), int(round(h * r))
        px, py = (self.size - nw) // 2, (self.size - nh) // 2
        canvas = np.full((self.size, self.size, 3), 114, np.uint8)       # letterbox seperti Ultralytics
        canvas[py:py + nh, px:px + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0   # BGR->RGB, NCHW

        pred = self.sess.run(None, {self.input_name: blob})[0][0]
        if pred.ndim == 2 and pred.shape[1] == 6 and pred.shape[0] > pred.shape[1]:
            # YOLO26 end-to-end: [300, 6] = x1, y1, x2, y2, skor, kelas (koordinat letterbox, sudah tanpa duplikat)
            out = []
            for x1, y1, x2, y2, s, _ in pred[pred[:, 4] >= self.conf]:
                out.append((max(0.0, (x1 - px) / r), max(0.0, (y1 - py) / r),
                            min(float(w), (x2 - px) / r), min(float(h), (y2 - py) / r), float(s)))
            return sorted(out, key=lambda t: -t[4])

        # YOLOv8: [5, N] = cx, cy, w, h, skor -> perlu NMS
        pred = pred.T if pred.shape[0] < pred.shape[1] else pred         # [N, 5]
        scores = pred[:, 4:].max(axis=1)
        keep = scores >= self.conf
        boxes, scores = pred[keep, :4], scores[keep]
        if not len(boxes):
            return []
        xywh = np.stack([(boxes[:, 0] - boxes[:, 2] / 2 - px) / r, (boxes[:, 1] - boxes[:, 3] / 2 - py) / r,
                         boxes[:, 2] / r, boxes[:, 3] / r], axis=1)
        idx = cv2.dnn.NMSBoxes(xywh.tolist(), scores.tolist(), self.conf, self.iou)
        out = []
        for i in np.array(idx).flatten():
            x, y, bw, bh = xywh[i]
            out.append((max(0.0, x), max(0.0, y), min(float(w), x + bw), min(float(h), y + bh), float(scores[i])))
        return sorted(out, key=lambda t: -t[4])


class PlateReader:
    """PP-OCRv5 rec ONNX + decode CTC (prapemrosesan sama dengan PaddleOCR: tinggi 48, normalisasi [-1, 1])."""

    def __init__(self, sess, chars, img_h=48, img_w=320):
        self.sess = sess
        self.input_name = sess.get_inputs()[0].name
        self.chars = chars
        self.img_h, self.img_w = img_h, img_w

    def read(self, crop):
        h, w = crop.shape[:2]
        img_w = max(self.img_w, int(self.img_h * w / max(h, 1)))
        rw = min(img_w, int(math.ceil(self.img_h * w / max(h, 1))))
        x = cv2.resize(crop, (max(rw, 1), self.img_h)).astype(np.float32)
        x = (x.transpose(2, 0, 1) / 255.0 - 0.5) / 0.5
        blob = np.zeros((1, 3, self.img_h, img_w), np.float32)
        blob[0, :, :, :x.shape[2]] = x

        prob = self.sess.run(None, {self.input_name: blob})[0][0]       # [T, kelas]
        if len(self.chars) < prob.shape[1]:                               # karakter spasi di akhir
            self.chars = self.chars + [' '] * (prob.shape[1] - len(self.chars))
        idx, p = prob.argmax(axis=1), prob.max(axis=1)
        text, conf, prev = [], [], -1
        for i, pi in zip(idx, p):
            if i != prev and i != 0:                                      # 0 = blank CTC
                text.append(self.chars[i]); conf.append(pi)
            prev = i
        return ''.join(text), float(np.mean(conf)) if conf else 0.0


class FastPlateReader:
    """OCR plat dengan pustaka fast-plate-ocr (model pretrained, ONNX Runtime). Antarmuka sama dengan PlateReader:
    read(crop_bgr) -> (teks, confidence). Pustaka menganggap array sudah dalam color mode model
    (PlateConfig.image_color_mode: "rgb" atau "grayscale") dan TIDAK mengonversi warna, jadi BGR dikonversi di sini.
    Resize (+ letterbox bila keep_aspect_ratio) dilakukan pustaka sesuai plate_config.yaml."""

    def __init__(self, model_name=None, model_dir=None):
        from fast_plate_ocr import LicensePlateRecognizer
        model_name = model_name or getattr(config, 'FPO_MODEL', 'cct-xs-v2-global-model')
        model_dir = model_dir if model_dir is not None else getattr(config, 'FPO_MODEL_DIR', '')
        if model_dir:
            if not os.path.isabs(model_dir):
                model_dir = os.path.join(smart_gate.PROJECT_ROOT, model_dir)
            onnx_path, cfg_path = self._find_local_files(model_dir)
            self.model = LicensePlateRecognizer(device='cpu', onnx_model_path=onnx_path, plate_config_path=cfg_path)
            self.name = f"fast-plate-ocr {os.path.splitext(os.path.basename(onnx_path))[0]} (offline)"
        else:
            self.model = LicensePlateRecognizer(hub_ocr_model=model_name, device='cpu')
            self.name = f"fast-plate-ocr {model_name.replace('-global-model', '').replace('-model', '')}"
        self.color_mode = self.model.config.image_color_mode           # "rgb" / "grayscale"

    @staticmethod
    def _find_local_files(model_dir):
        """Cari tepat satu file .onnx dan plate_config.yaml (atau *plate_config.yaml / *config.yaml
        seperti nama file cache hub) di folder model_dir."""
        if not os.path.isdir(model_dir):
            raise FileNotFoundError(f"Folder FPO_MODEL_DIR tidak ditemukan: {model_dir}")
        files = sorted(os.listdir(model_dir))
        onnx = [f for f in files if f.lower().endswith('.onnx')]
        if len(onnx) != 1:
            raise FileNotFoundError(f"FPO_MODEL_DIR harus berisi tepat satu file .onnx (ada {len(onnx)}): {model_dir}")
        yamls = [f for f in files if f.lower().endswith(('.yaml', '.yml'))]
        cfg = next((f for f in yamls if f.lower() == 'plate_config.yaml'), None) \
            or next((f for f in yamls if 'config' in f.lower()), None)
        if not cfg:
            raise FileNotFoundError(f"plate_config.yaml tidak ditemukan di FPO_MODEL_DIR: {model_dir}")
        return os.path.join(model_dir, onnx[0]), os.path.join(model_dir, cfg)

    def read(self, crop):
        if crop.ndim == 2:
            img = crop if self.color_mode == 'grayscale' else cv2.cvtColor(crop, cv2.COLOR_GRAY2RGB)
        else:
            img = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY if self.color_mode == 'grayscale' else cv2.COLOR_BGR2RGB)
        pred = self.model.run(img, return_confidence=True, remove_pad_char=True)[0]
        text = pred.plate
        probs = pred.char_probs
        # char_probs mencakup SEMUA slot (max_plate_slots) termasuk slot padding yang biasanya ~1.0;
        # rata-rata hanya diambil dari slot karakter hasil baca agar confidence tidak menggelembung.
        conf = float(np.mean(probs[:len(text)])) if probs is not None and len(text) else 0.0
        return text, conf


class _OpenVINOSession:
    """Membungkus model OpenVINO agar antarmukanya sama dengan onnxruntime.InferenceSession
    (get_inputs()[0].name/.shape dan run(None, {nama: array})), sehingga PlateDetector/PlateReader tidak berubah.
    OpenVINO membaca file .onnx langsung, jadi tidak perlu konversi model tambahan."""

    def __init__(self, core, path):
        from types import SimpleNamespace
        self.model = core.compile_model(path, 'CPU', {'PERFORMANCE_HINT': 'LATENCY'})
        port = self.model.inputs[0]
        shape = [d.get_length() if d.is_static else None for d in port.get_partial_shape()]
        self._inputs = [SimpleNamespace(name=port.get_any_name(), shape=shape)]
        self.output = self.model.outputs[0]
        self.request = self.model.create_infer_request()

    def get_inputs(self):
        return self._inputs

    def run(self, _output_names, feed):
        res = self.request.infer({0: next(iter(feed.values()))})
        return [res[self.output].copy()]


def _open_sessions(paths):
    """Buka model sesuai config.ALPR_RUNTIME: "AUTO" (OpenVINO bila terpasang, selain itu ONNX Runtime),
    "OPENVINO", atau "ONNXRUNTIME". Mengembalikan (daftar sesi, nama runtime)."""
    pref = str(getattr(config, 'ALPR_RUNTIME', 'AUTO')).upper()
    if pref in ('AUTO', 'OPENVINO'):
        try:
            import openvino as ov
            core = ov.Core()
            return [_OpenVINOSession(core, p) for p in paths], f'OpenVINO {ov.__version__.split("-")[0]} CPU'
        except Exception as e:
            if pref == 'OPENVINO':
                raise
            if not isinstance(e, ImportError):
                print(f"[WARN] OpenVINO gagal dipakai ({e}), memakai ONNX Runtime.")
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.log_severity_level = 3
    return ([ort.InferenceSession(p, opts, providers=['CPUExecutionProvider']) for p in paths],
            f'ONNX Runtime {ort.__version__} CPU')


class LocalALPR:
    """Deteksi & pembacaan plat nomor offline di Mini PC."""

    def __init__(self, model_dir: str = None, det_conf: float = None):
        model_dir = model_dir or getattr(config, 'ALPR_MODEL_DIR', 'alpr_model/weightsnew')
        if not os.path.isabs(model_dir):
            model_dir = os.path.join(smart_gate.PROJECT_ROOT, model_dir)
        det_path = os.path.join(model_dir, getattr(config, 'ALPR_DET_FILE', 'plate_det.onnx') or 'plate_det.onnx')
        rec_path = os.path.join(model_dir, 'plate_rec.onnx')
        dict_path = os.path.join(model_dir, 'plate_rec_dict.txt')
        if not os.path.exists(det_path):
            raise FileNotFoundError(f"File model ALPR tidak ditemukan: {det_path}")

        # Mesin OCR: fast-plate-ocr (FASTPLATE) atau PP-OCRv5 (PADDLE). FASTPLATE yang gagal -> PP-OCRv5.
        self.ocr = str(getattr(config, 'ALPR_OCR', 'PADDLE')).upper()
        self.reader = None
        if self.ocr == 'FASTPLATE':
            try:
                self.reader = FastPlateReader()
                self.ocr_name = self.reader.name
            except Exception as e:
                why = "pustaka fast-plate-ocr tidak terpasang" if isinstance(e, ImportError) else str(e)
                print(f"[WARN] fast-plate-ocr tidak bisa dimuat ({why}). Memakai PP-OCRv5.")
                self.ocr = 'PADDLE'

        if self.reader is None:
            for p in (rec_path, dict_path):
                if not os.path.exists(p):
                    raise FileNotFoundError(f"File model ALPR tidak ditemukan: {p}")
            with open(dict_path, encoding='utf-8') as f:
                chars = ['blank'] + [ln.rstrip('\r\n') for ln in f if ln.rstrip('\r\n')]
            (det_sess, rec_sess), self.runtime = _open_sessions([det_path, rec_path])
            self.reader = PlateReader(rec_sess, chars)
            self.ocr_name = "PP-OCRv5"
        else:
            (det_sess,), self.runtime = _open_sessions([det_path])
        self.detector = PlateDetector(det_sess,
                                      conf=det_conf if det_conf is not None else getattr(config, 'ALPR_DET_CONF', 0.5))

        # Pemanasan agar pindaian pertama tidak lambat
        self.recognize(np.zeros((480, 640, 3), np.uint8))
        print(f"[OK] ALPR lokal siap (YOLO {self.detector.size}px + {self.ocr_name}, {self.runtime})")
        print(f"     Model: {model_dir}")

    def recognize(self, image: np.ndarray) -> dict:
        """Baca semua plat pada citra BGR -> {"results": [...], "usage": {...}, "success": bool, "error": str | None}.
        Plat yang sesuai pola diurutkan lebih dulu.
        usage: local_ms = waktu baca plat (deteksi YOLO + pemotongan citra + OCR)."""
        try:
            t0 = time.perf_counter()
            results = []
            for x1, y1, x2, y2, det_conf in self.detector.detect(image):
                crop = crop_plate(image, x1, y1, x2, y2)
                if self.ocr != 'FASTPLATE' or getattr(config, 'FPO_MAIN_LINE', False):
                    crop = crop_main_line(crop)
                if crop.size == 0:
                    continue
                raw, ocr_conf = self.reader.read(crop)
                plate = fix_plate(raw)
                results.append({
                    "plate_text": format_plate(plate) if plate else clean(raw),
                    "confidence": round(ocr_conf, 3),
                    "bbox": {"xmin": int(x1), "ymin": int(y1), "xmax": int(x2), "ymax": int(y2)},
                    "region": {"code": "id", "score": det_conf},
                    "vehicle": {},
                    "candidates": [{"plate": clean(raw), "score": round(ocr_conf, 3)}],
                    "valid": bool(plate),
                    "raw_text": raw,
                })
            results = [r for r in results if r["plate_text"]]
            results.sort(key=lambda r: (not r["valid"], -r["confidence"] * r["region"]["score"]))
            return {"results": results, "usage": {"local_ms": int((time.perf_counter() - t0) * 1000)},
                    "success": True, "error": None}
        except Exception as e:
            print(f"[ERROR] ALPR lokal gagal: {e}")
            return {"results": [], "usage": {}, "success": False, "error": f"ALPR lokal gagal: {e}"}


class AlprUnavailable:
    """Pengganti saat model ALPR gagal dimuat: setiap pembacaan mengembalikan error, sehingga main.py tetap hidup
    (push button, dashboard, dan proteksi IR 2 tetap berfungsi)."""

    def __init__(self, reason: str):
        self.error = f"ALPR lokal tidak bisa dimuat: {reason}"

    def recognize(self, image: np.ndarray) -> dict:
        return {"results": [], "usage": {}, "success": False, "error": self.error}


def create_alpr():
    """Muat ALPR lokal. Jika gagal (model/onnxruntime belum ada), gerbang tetap jalan tanpa pembacaan plat."""
    try:
        return LocalALPR()
    except Exception as e:
        print(f"[ERROR] ALPR lokal tidak bisa dimuat ({e}). Plat tidak bisa dibaca, gerbang hanya bisa dibuka manual. "
              "Periksa folder model & onnxruntime, lalu jalankan ulang main.py.")
        return AlprUnavailable(str(e))


def draw_results(image: np.ndarray, results: list) -> np.ndarray:
    """
    Gambar bounding box dan teks plat pada gambar.

    Args:
        image: Gambar asli
        results: Daftar "results" dari recognize()

    Returns:
        Gambar dengan anotasi
    """
    annotated = image.copy()
    h_img, w_img = annotated.shape[:2]

    for r in results:
        bbox = r.get("bbox", {})
        if not bbox:
            continue

        # Koordinat bounding box
        x1 = int(bbox.get("xmin", 0))
        y1 = int(bbox.get("ymin", 0))
        x2 = int(bbox.get("xmax", 0))
        y2 = int(bbox.get("ymax", 0))

        plate_text = r.get("plate_text", "???")
        confidence = r.get("confidence", 0.0)

        # Gambar bounding box
        cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 255, 0), 2)

        # Label
        label = f"{plate_text} ({confidence:.0%})"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
        cv2.rectangle(annotated, (x1, y1 - th - 10), (x1 + tw, y1), (0, 255, 0), -1)
        cv2.putText(
            annotated, label, (x1, y1 - 5),
            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2
        )

    return annotated
