import chromadb

path = r"C:\Users\Harsh\Documents\VS Code\data\memory_backup_20261212"
client = chromadb.PersistentClient(path=path)
cols = client.list_collections()
print("Collections:", [c.name for c in cols])
for c in cols:
    col = client.get_collection(c.name)
    cnt = col.count()
    print(f"\nCollection: {c.name} | count={cnt} | metadata={col.metadata}")
    if cnt > 0:
        res = col.get(limit=3, include=["documents", "metadatas", "embeddings"])
        for i in range(len(res["ids"])):
            doc = res["documents"][i] or ""
            emb = res["embeddings"][i]
            meta = res["metadatas"][i]
            print(f"  [{i}] id={res['ids'][i]} meta={meta}")
            print(f"      text[:100]={doc[:100]!r}")
            print(f"      len(emb)={len(emb)} first5={[round(float(x), 6) for x in emb[:5]]}")
