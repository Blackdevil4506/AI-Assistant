import os
from dotenv import load_dotenv
load_dotenv(".env")
from google import genai
from google.genai import types

client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
try:
    res = client.models.embed_content(
        model="models/gemini-embedding-001",
        contents="Hello Jarvis memory test",
        config=types.EmbedContentConfig(task_type="RETRIEVAL_DOCUMENT"),
    )
    emb = res.embeddings[0].values
    print("OK len(emb)=", len(emb), "first5=", [round(x, 6) for x in emb[:5]])
except Exception as e:
    print("ERROR:", type(e).__name__, e)
    for m in client.models.list():
        if "embed" in m.name.lower():
            print("  model:", m.name)
