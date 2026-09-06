"""临时脚本：复现 rag_simple.py 的切分方式，打印 chunk 看结构（用完即删）"""
from pathlib import Path

from langchain_community.document_loaders import TextLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter

BASE_DIR = Path(__file__).resolve().parent.parent
file_path = str(BASE_DIR / "data/sop/sop_document.txt")

loader = TextLoader(file_path, encoding="utf-8")
documents = loader.load()

splitter = RecursiveCharacterTextSplitter(
    chunk_size=500,
    chunk_overlap=50,
    separators=["\n\n", "\n", "。"],
)
chunks = splitter.split_documents(documents)

print(f"共切出 {len(chunks)} 个 chunk\n")
for i, c in enumerate(chunks):
    text = c.page_content.replace("\n", " ")
    print(f"--- chunk[{i:02d}] len={len(c.page_content):3d} ---")
    print(text[:150])
    print()
