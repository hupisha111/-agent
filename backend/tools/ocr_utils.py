"""
OCR 模块 — 从图片/视频中提取文字和结构化信息
改造：闭包模式 + 无预处理 + 正则提示 + 关键帧检测
"""
import logging
import os
import re
import tempfile
from typing import Optional

import cv2# cv2是啥
import numpy as np
from backend.test.perf_metrics import log_duration, start_timer

logger = logging.getLogger(__name__)# logging是一个对象吗,logger是什么呢,我只知道log是日志打印,具体不太清楚

OCR_CONFIDENCE_THRESHOLD = 0.6# 为什么这个变量名要大写? :大写表示变量是配置常量
KEYFRAME_THRESHOLD = 30


# ==========================================
# 1. 噪声清洗（保留 4 条硬规则，不扩展）
# ==========================================
def _clean_ocr_text(text: str) -> str:
    """基础噪声清洗：去单字符、短乱码"""
    if not text:
        return ""
    blocks = text.split()# split是把text拆成了什么样,text这个str类型是怎么来的,按理说OCR初步返回的是列表是吗: split按照文本中的空格,换行等把文本切成列表
    cleaned = []
    for block in blocks:
        block = block.strip()# strip是什么函数,什么作用: 去掉字符串两端的空白字符（空格、tab、换行）
        if not block:
            continue
        # 单字符 → 噪声
        if len(block) == 1:
            continue
        # 纯数字且 < 4 位 → 噪声
        if block.isdigit() and len(block) < 4:
            continue
        # 恰好 2 个汉字 → 大概率误识别
        if len(block) == 2 and all('一' <= c <= '鿿' for c in block):# all('一' <= c <= '鿿' for c in block),这是什么意思: all()指里面所有值都为True才返回true,'一' <= c <= '鿿'表示编码里的所有汉字
            continue
        # 数字+汉字混着且 < 5 字符 → 噪声
        if len(block) < 5:
            has_digit = any(c.isdigit() for c in block)# 讲解,我猜它是任意存在数字的意思,c in block,c和block分别什么样: 任意有数字则true
            has_chinese = any('一' <= c <= '鿿' for c in block)
            if has_digit and has_chinese:
                continue
        cleaned.append(block)
    return " ".join(cleaned)#join函数怎么用: cleaned是一个str列表,join把它们拼成一句话(str),中间用" "作为胶水把它们拼在一起


# ==========================================
# 2. 正则提示（你来修改正则表达式）
# ==========================================
def _extract_sn_hint(text: str) -> Optional[str]: #TODO 这一整段我都看不懂
    """正则扫描可能的 SN 码 → 提示 LLM（可能漏/错）"""
    if not text:
        return None
    # 带前缀格式：SN:xxx / S/N xxx / 序列号：xxx
    prefix_pattern = r'(?:SN|S/N|序列号|出厂编号)[:\s\-]*([A-Za-z0-9]{9,20})' #TODO 这是啥意思,正则的语法格式
    match = re.search(prefix_pattern, text, re.IGNORECASE)#rp是什么
    if match:
        code = match.group(1).upper()
        if code.upper().startswith("SN"):
            code = code[2:]
        return code if len(code) >= 9 else None
    # 兜底：独立 9-20 位字母数字组合
    fallback = r'\b(?=.*[A-Z])(?=.*[0-9])[A-Z0-9]{9,20}\b'
    match = re.search(fallback, text.upper())
    return match.group(0) if match else None



# ==========================================
# 3. 闭包工厂函数
# ==========================================
def make_ocr_extractor():
    """外层：初始化 OCR 引擎，返回内层提取函数"""
    init_started = start_timer()

    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "1")#TODO 这两个配置常量是什么,setdefault是设置默认值吗,如果它们已经有值了呢
    os.environ.setdefault("GLOG_minloglevel", "2")

    from paddleocr import PaddleOCR#TODO 为什么这个import放在这,不放在模块顶部
    logger.info("[OCR] 正在初始化 PaddleOCR 引擎...")
    # PaddlePaddle>=3.3 的 oneDNN PIR 转换有 bug，CPU 推理必崩，须禁用（Paddle#77340）
    ocr = PaddleOCR(use_textline_orientation=True, lang='ch', enable_mkldnn=False)
    log_duration("ocr.init.engine", init_started)
    logger.info("[OCR] PaddleOCR 引擎初始化完成")

    # ==========================================
    # 4. 图片处理
    # ==========================================
    def _ocr_image(image_bytes: bytes) -> str:
        """图片 → OCR 原始文本（无预处理）"""
        nparr = np.frombuffer(image_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("无法解析图像数据")# TODO raise是什么意思

        result = ocr.ocr(img)
        if not result or not result[0]:
            return ""

        # PaddleOCR>=3.7 返回 dict(OCRResult)：文本/置信度分列在 rec_texts/rec_scores
        page = result[0]
        texts = []
        for text, confidence in zip(page.get("rec_texts", []), page.get("rec_scores", [])):
            if text and confidence is not None and confidence >= OCR_CONFIDENCE_THRESHOLD:
                texts.append(text)
        return " ".join(texts)

    # ==========================================
    # 5. 视频处理
    # ==========================================
    def _ocr_video(video_bytes: bytes) -> str:
        """视频 → 关键帧检测 + OCR + 去重"""
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
            tmp.write(video_bytes)
            temp_path = tmp.name

        try:
            cap = cv2.VideoCapture(temp_path)
            if not cap.isOpened():
                raise ValueError("无法打开视频文件")

            prev_gray = None
            seen = {}  # dict[text] = confidence，同文本保留最高置信度

            while True:
                ret, frame = cap.read()
                if not ret:
                    break

                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

                # 关键帧检测：画面没变则跳过
                if prev_gray is not None:
                    diff = cv2.absdiff(gray, prev_gray)
                    if diff.mean() < KEYFRAME_THRESHOLD:
                        continue

                prev_gray = gray

                result = ocr.ocr(gray)
                if result and result[0]:
                    page = result[0]
                    for text, confidence in zip(page.get("rec_texts", []), page.get("rec_scores", [])):
                        if text and confidence is not None and confidence >= OCR_CONFIDENCE_THRESHOLD:
                            clean = _clean_ocr_text(text)
                            if clean and (clean not in seen or confidence > seen[clean]):
                                seen[clean] = confidence

            cap.release()
            return " ".join(seen.keys())
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    # ==========================================
    # 6. 内层函数（controller 直接调用的入口）
    # ==========================================
    def ocr_extract(file_bytes: bytes, file_type: str = "image") -> dict:
        """从图片或视频中提取文字和结构化提示。

        Args:
            file_bytes: 图片或视频的原始字节流
            file_type: "image" 或 "video"

        Returns:
            {"text": 清洗后的全文,
             "sn_hint": 正则找到的可能 SN 码（仅供参考，LLM 需自行验证）}
        """
        started_at = start_timer()
        try:
            if file_type == "video":
                raw_text = _ocr_video(file_bytes)
            else:
                raw_text = _ocr_image(file_bytes)

            clean_text = _clean_ocr_text(raw_text) if raw_text else ""

            output = {
                "text": clean_text,
                "sn_hint": _extract_sn_hint(clean_text),
            }
            log_duration("ocr.extract", started_at, file_type=file_type, text_chars=len(clean_text))
            return output
        except Exception as e:
            logger.error(f"[OCR] 提取失败: {e}")
            log_duration("ocr.extract_failed", started_at, file_type=file_type, error_type=type(e).__name__)
            return {"text": "", "sn_hint": None}

    return ocr_extract
