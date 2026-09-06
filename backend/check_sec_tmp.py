"""临时脚本 v3：精确判定每个 SOP 小节正文是否完整进 chunk（用完即删）
判据：把源文与 chunk 都做空白折叠后做子串比较，避免 splitter 规范化换行造成的误判。
节边界 = 下一个标题行（含 1~3 级编号行 + 汉字段落标题），避免 2.6.2 吞掉尾部大段。
"""
import re
from pathlib import Path

from langchain_community.document_loaders import TextLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter

BASE_DIR = Path(__file__).resolve().parent.parent
file_path = str(BASE_DIR / "data/sop/sop_document.txt")

loader = TextLoader(file_path, encoding="utf-8")
text = loader.load()[0].page_content

splitter = RecursiveCharacterTextSplitter(
    chunk_size=500,
    chunk_overlap=50,
    separators=["\n\n", "\n", "。"],
)
chunks = splitter.split_documents(loader.load())

norm = lambda s: re.sub(r"\s+", " ", s).strip()
norm_chunks = [norm(c.page_content) for c in chunks]

# 所有"节/段锚点行"：编号 1~3 级标题行 + 汉字段落标题行
anchor_re = re.compile(r"^\s*(?:\d\.\d\.\d|\d\.\d|\d\s|[一-龥])", re.M)
# 上一版发现：只按 3 级编号切，2.6.2 会吞到文档尾。这里把 2 级编号也作边界；
# 汉字段标题只作 2.6.2 之后的收尾锚（仍被列为"非目标段"，不参与完整性判定）。
sec_head_re = re.compile(r"^(\d\.\d\.\d)\s", re.M)
sec_starts = [(m.group(1), m.start()) for m in sec_head_re.finditer(text)]
sec_boundaries = [s for _, s in sec_starts]
# 2.6.2 与文档尾之间的汉字段标题作为它的截止点
tail_anchors = [m.start() for m in re.finditer(
    r"(?m)^(?:工单流转与状态管理|关键词到SOP段落|RAG 检索优化建议|默认兜底回复|附件：)", text)]

ordered = ["2.1.1", "2.1.2", "2.1.3", "2.2.1", "2.2.2", "2.2.3", "2.2.4", "2.2.5",
           "2.3.1", "2.3.2", "2.4.1", "2.4.2", "2.4.3", "2.5.1", "2.5.2", "2.5.3",
           "2.6.1", "2.6.2"]

def section_end(start):
    nxt = [s for s in sec_boundaries if s > start + 1]
    cuts = nxt[:1] + [a for a in tail_anchors if a > start + 1]
    return min(cuts) if cuts else len(text)

sections = {}
for num, start in sec_starts:
    sections[num] = text[start:section_end(start)]

print(f"识别 {len(sections)} 个小节\n")
bad = []
for num in ordered:
    full = sections[num]
    nfull = norm(full)
    ok = any(nfull in nc for nc in norm_chunks)
    if ok:
        print(f"  {num}: 正文{len(full):3d}字  ✅ 完整在单个 chunk")
    else:
        # 细看：拆成 5 段分别测，看断在哪
        L = len(nfull)
        segs = [nfull[max(0, int(L * i / 5)):int(L * (i + 1) / 5)] for i in range(5)]
        miss = [i for i, s in enumerate(segs) if not any(s in nc for nc in norm_chunks)]
        print(f"  {num}: 正文{len(full):3d}字  !! 未完整入单 chunk  五段缺失={miss}")
        bad.append(num)

print(f"\n未完整落入单个 chunk 的小节数: {len(bad)}  {bad}")
