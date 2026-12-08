# -*-coding  : utf-8 -*-
# @Author    : zhangtao
# @File      : scheduler.py
# @Desc      : 逐页 PDF 质量检查与 PaddleOCR 3.x 回退。不会写入数据库
# @Time      : 2026/11/6 10:50
# @Software  : PyCharm

import os
from pathlib import Path
import unicodedata
from threading import Lock

_engine = None
_lock = Lock()


def quality_issue(text):
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return 'empty'
    bad = sum(c == '\ufffd' or unicodedata.category(c) in {'Co', 'Cc', 'Cn'} for c in chars)
    if bad / len(chars) > 0.02 or '(cid:' in text:
        return 'invalid_characters'
    # 默认面向中文/英文档案；不以中文比例判断，数字表格也可通过。
    unusual = sum(c.isalpha() and not ('\u3400' <= c <= '\u9fff')
                  and 'LATIN' not in unicodedata.name(c, '') for c in chars)
    if unusual / len(chars) > 0.25:
        return 'unexpected_script'
    if len(chars) >= 20 and sum(c.isalnum() for c in chars) / len(chars) < 0.3:
        return 'excessive_symbols'
    return None


def local_model_options(config):
    """在导入 Paddle 前验证所有启用模型，不回退到下载或默认缓存。"""
    options = {}
    for kind, parameter in [('detection', 'text_detection'),
                            ('recognition', 'text_recognition'),
                            ('orientation', 'textline_orientation')]:
        value = getattr(config, f'ocr_{kind}_model_dir')
        path = Path(value).expanduser().resolve() if value.strip() else None
        required = ('inference.yml', 'inference.pdiparams')
        if path is None or not path.is_dir():
            raise RuntimeError(f'OCR {kind} 模型目录不存在：{value}')
        missing = [name for name in required if not (path / name).is_file()
                   or (path / name).stat().st_size == 0]
        if not any((path / name).is_file() and (path / name).stat().st_size
                   for name in ('inference.json', 'inference.pdmodel')):
            missing.append('inference.json 或 inference.pdmodel')
        if missing:
            raise RuntimeError(f'OCR {kind} 模型文件缺失或为空：{path}；{", ".join(missing)}')
        options[f'{parameter}_model_dir'] = str(path)
        options[f'{parameter}_model_name'] = getattr(config, f'ocr_{kind}_model_name')
    return options


def initialize_ocr(config=None):
    """启动时检查、加载并预热；失败不发布半初始化引擎。"""
    global _engine
    if config is None:
        from core.config import configs
        config = configs
    with _lock:
        if _engine is not None:
            return
        options = local_model_options(config)
        # 必须在导入 PaddleOCR/PaddleX 前设置；本地目录才是避免下载的关键。
        os.environ['PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK'] = 'True'
        try:
            import paddle
            if config.ocr_device.startswith('gpu'):
                if not paddle.is_compiled_with_cuda():
                    raise RuntimeError('当前 PaddlePaddle 不支持 CUDA，请安装匹配的 GPU 包')
            from paddleocr import PaddleOCR
            engine = PaddleOCR(device=config.ocr_device,
                               use_doc_orientation_classify=False,
                               use_doc_unwarping=False, use_textline_orientation=True,
                               **options)
            import numpy as np
            from PIL import Image, ImageDraw
            image = Image.new('RGB', (640, 160), 'white')
            ImageDraw.Draw(image).text((20, 60), 'OCR warmup 123456', fill='black', stroke_width=1)
            # 消费迭代器，确保延迟推理也在启动阶段执行；不要求识别出文字。
            list(engine.predict(np.array(image)[:, :, ::-1].copy()))
        except Exception as exc:
            raise RuntimeError(f'OCR 离线初始化或预热失败：{exc}') from exc
        _engine = engine


def recognize(image):
    from core.config import configs
    initialize_ocr()
    with _lock:
        lines, scores = [], []
        for result in _engine.predict(image):
            for text, score in zip(result['rec_texts'], result['rec_scores']):
                if str(text).strip():
                    lines.append(str(text))
                    scores.append(float(score))
        if not scores or sum(scores) / len(scores) < configs.ocr_min_confidence:
            raise ValueError('OCR 结果为空或置信度过低，需要人工复核')
        return '\n'.join(lines), sum(scores) / len(scores)


def extract_pdf(data, *, force_ocr=False, should_continue=None):
    from core.config import configs
    if not data or b'%PDF-' not in data[:1024]:
        raise ValueError('文件不是有效的 PDF')
    if len(data) > configs.material_attachment_max_bytes:
        raise ValueError('PDF 超过大小限制')
    try:
        import pypdfium2 as pdfium
        import numpy as np
    except ImportError as exc:
        raise RuntimeError('请安装 requirements-ocr.txt 中的 PDF/OCR 依赖') from exc
    try:
        document = pdfium.PdfDocument(data)
    except Exception as exc:
        raise ValueError('PDF 无法打开，文件可能损坏或加密') from exc
    pages = []
    try:
        if len(document) > configs.ocr_max_pages:
            raise ValueError('PDF 页数超过处理限制')
        for index in range(len(document)):
            if should_continue and not should_continue():
                raise InterruptedError('PDF 解析已中断')
            page = document[index]
            try:
                textpage = page.get_textpage()
                try:
                    text = textpage.get_text_range()
                finally:
                    textpage.close()
                reason = quality_issue(text)
                confidence = None
                method = 'native'
                # 大图页即使存在页眉/页码也需要 OCR，避免遗漏扫描正文。
                from pypdfium2 import raw
                large_image = any(obj.type == raw.FPDF_PAGEOBJ_IMAGE and
                                  (obj.get_bounds()[2] - obj.get_bounds()[0]) *
                                  (obj.get_bounds()[3] - obj.get_bounds()[1]) >
                                  page.get_width() * page.get_height() * 0.3
                                  for obj in page.get_objects())
                if force_ocr or reason or large_image:
                    scale = min(configs.ocr_dpi / 72, (configs.ocr_max_pixels /
                                (page.get_width() * page.get_height())) ** 0.5)
                    bitmap = page.render(scale=scale)
                    try:
                        image = np.array(bitmap.to_pil().convert('RGB'))[:, :, ::-1].copy()
                    finally:
                        bitmap.close()
                    if image.min() >= 250:
                        text, method = '', 'blank'
                    else:
                        text, confidence = recognize(image)
                        if quality_issue(text):
                            raise ValueError(f'第 {index + 1} 页 OCR 文本质量异常，需要人工复核')
                        method = 'ocr'
                pages.append(dict(page=index + 1, text=text, method=method,
                                  reason=reason or ('large_image' if large_image else None),
                                  confidence=confidence))
            finally:
                page.close()
        if should_continue and not should_continue():
            raise InterruptedError('PDF 解析已中断')
        text = '\n\n'.join(p['text'] for p in pages if p['text'].strip())
        if not text.strip():
            raise ValueError('PDF 没有可识别正文')
        return dict(text=text, page_count=len(pages), pages=pages)
    finally:
        document.close()
