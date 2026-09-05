# JARVIS — Phase 2: Memory Persistence

## Status
COMPLETE

## Phase Objective
Replace the transient `NullLongTermAdapter` memory persistence stub with a real, production-ready vector-database-backed `LongTermStorageAdapter` while strictly preserving JARVIS's existing layered memory architecture (Working, ShortTerm, Episodic, and LongTerm). Implement intentional, tool-driven long-term fact storage (`remember_fact`), embedding provider abstractions, and local persistent vector storage.

## Scope
- Abstract `EmbeddingProvider` interface (`memory/embeddings/provider.py`).
- Google Gemini embedding provider implementation (`memory/embeddings/gemini.py`).
- Production `ChromaLongTermAdapter` using local persistent ChromaDB storage (`memory/adapters/chroma.py`).
- Long-term memory query and write contracts in `MemoryManager` (`memory/manager.py`).
- Dedicated user-facing agent tool `remember_fact` (`agent/tools/memory.py`).
- String ID conversion across all memory types (`memory/types.py`).
- Shared memory instance lifecycle wiring in `runtime/launcher.py` and `agent/core.py`.
- Graceful degradation and fallbacks when embedding or vector storage dependencies are absent.

## Out of Scope
- Automatic uncurated persistence of every conversational turn.
- Raw binary/multimodal image persistence into ChromaDB vector collections.
- Automatic background conversation summarization into long-term memories.
- Modification of `WorkingMemory`, `ShortTermMemory`, or `EpisodicMemory` internals.

## Architecture Before the Phase
Before Phase 2, `MemoryManager` utilized `NullLongTermAdapter` (`memory/types.py`), which returned empty lists for all semantic searches and discarded all persisted memories on shutdown. Long-term semantic retrieval across sessions was impossible.

```
AgentCore
 ↓
MemoryManager
 ↓
NullLongTermAdapter (Discards everything; no vector DB)
```

## Architecture After the Phase
Phase 2 introduced persistent vector storage backed by ChromaDB and Gemini dense embeddings, isolated cleanly behind `ChromaLongTermAdapter`:

```
User Intent ("Remember that I prefer dark mode")
       ↓
  AgentCore (via reasoning or tool calling)
       ↓
  ToolDispatcher ──► remember_fact (agent/tools/memory.py)
                           ↓
                     MemoryManager (memory/manager.py)
                           ↓
                 ChromaLongTermAdapter (memory/adapters/chroma.py)
                     │                 │
                     ▼                 ▼
          GeminiEmbeddingProvider   Local ChromaDB Store
          (text-embedding-004)      (.jarvis/chroma_db)
```

## Major Components

### 1. Embedding Provider Abstraction (`memory/embeddings/provider.py`)
Defines the `EmbeddingProvider` interface:
```python
class EmbeddingProvider(ABC):
    async def embed_query(self, text: str) -> List[float]: ...
    async def embed_documents(self, texts: List[str]) -> List[List[float]]: ...
    @property
    def dimension(self) -> int: ...
```

### 2. Gemini Embedding Provider (`memory/embeddings/gemini.py`)
Implements `EmbeddingProvider` using Google's `text-embedding-004` (768-dimensional embeddings). Implements caching, exponential backoff, and graceful fallback handling.

### 3. Chroma Long-Term Adapter (`memory/adapters/chroma.py`)
Implements `LongTermStorageAdapter`. Manages a local ChromaDB persistent client at `.jarvis/chroma_db` (or configurable store directory). Maps `MemoryItem` objects to Chroma collections with metadata filtering (`category`, `tags`, `importance`, `created_at`).

### 4. Memory Tool: `remember_fact` (`agent/tools/memory.py`)
Registered tool allowing the agent to intentionally record facts, user preferences, and operational rules into long-term persistent memory with importance ratings (1-10) and tags.

### 5. MemoryManager Integration (`memory/manager.py`)
Maintains unified access across all four tiers:
- `working`: in-memory scratchpad.
- `short_term`: recent conversational turns.
- `episodic`: structured event/interaction log (`episodes.json`).
- `long_term`: vector-indexed persistent memory via `ChromaLongTermAdapter`.

## Files Created

| File | Purpose | Verification |
| :--- | :--- | :--- |
| [`memory/adapters/chroma.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/memory/adapters/chroma.py) | ChromaDB persistent storage adapter implementing `LongTermStorageAdapter` | STRUCTURALLY VERIFIED |
| [`memory/adapters/__init__.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/memory/adapters/__init__.py) | Package initialization for memory storage adapters | STRUCTURALLY VERIFIED |
| [`memory/embeddings/provider.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/memory/embeddings/provider.py) | Abstract base class protocol for vector embedding models | STRUCTURALLY VERIFIED |
| [`memory/embeddings/gemini.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/memory/embeddings/gemini.py) | Gemini `text-embedding-004` dense vector provider | STRUCTURALLY VERIFIED |
| [`memory/embeddings/__init__.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/memory/embeddings/__init__.py) | Package initialization for vector embedding providers | STRUCTURALLY VERIFIED |
| [`agent/tools/memory.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/agent/tools/memory.py) | `remember_fact` agent tool definition for deliberate memory storage | STRUCTURALLY VERIFIED |

## Files Modified

| File | What Changed | Why |
| :--- | :--- | :--- |
| [`memory/types.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/memory/types.py) | Updated `MemoryItem.id` to accept string UUIDs instead of strictly integer IDs. | Vector backends generate UUID hex strings. |
| [`memory/manager.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/memory/manager.py) | Accepted `LongTermStorageAdapter` injection; exposed semantic search and remember methods. | Enables real persistent storage across session boundaries. |
| [`runtime/launcher.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/runtime/launcher.py) | Instantiated `GeminiEmbeddingProvider`, `ChromaLongTermAdapter`, and wired single shared `MemoryManager` instance. | Ensures `AgentCore`, `ReasoningEngine`, and `MemoryLayerService` share identical memory state. |
| [`agent/core.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/agent/core.py) | Updated memory turn hooks (`on_turn_start`, `on_turn_end`) and context fetching. | Coordinates turn memory updates with `MemoryManager`. |

## Key Interfaces

### `LongTermStorageAdapter` Protocol
```python
class LongTermStorageAdapter(ABC):
    async def save(self, item: MemoryItem) -> str: ...
    async def search(self, query: str, top_k: int = 5, category: Optional[str] = None) -> List[MemoryItem]: ...
    async def delete(self, item_id: str) -> bool: ...
    async def clear(self) -> None: ...
```

### `remember_fact` Tool
```python
@tool(
    name="remember_fact",
    description="Save an important fact, user preference, or piece of information to long-term persistent memory.",
    parameters={
        "type": "object",
        "properties": {
            "fact": {"type": "string"},
            "category": {"type": "string"},
            "importance": {"type": "integer", "minimum": 1, "maximum": 10},
            "tags": {"type": "array", "items": {"type": "string"}}
        },
        "required": ["fact"]
    }
)
async def remember_fact(fact: str, category: str = "general", importance: int = 5, tags: list[str] = None) -> ToolResult: ...
```

## Execution / Data Flow
1. User provides a key preference or rule (e.g. "Remember that my main coding language is Python").
2. The agent executes `remember_fact(fact="User's main coding language is Python", category="preference", importance=8)`.
3. `agent/tools/memory.py` invokes `memory_manager.remember(...)`.
4. `MemoryManager` constructs a `MemoryItem` with a generated UUID, timestamp, metadata, and tags.
5. `ChromaLongTermAdapter.save()` invokes `GeminiEmbeddingProvider.embed_documents()` to compute dense vector embeddings.
6. The item and embedding vector are persisted to the local Chroma collection on disk.
7. On subsequent user turns, `MemoryManager.get_context(user_text)` queries ChromaDB via `embed_query()`, retrieving relevant facts into `MemoryContext.long_term_memories` and injecting them into the system prompt.

## Security Considerations
- **Isolated Storage**: Vector index files are saved under `.jarvis/chroma_db/` within the user workspace, preventing unauthorized access across system users.
- **Intentional Persistence**: Blind auto-summarization is disabled to prevent accidental storage of transient tokens, secrets, or passwords spoken during a single session.
- **Controlled Metadata**: Metadata dictionary keys are sanitized and type-checked before ingestion to prevent database injection or malformed Chroma metadata queries.

## Testing & Validation

### Structural Validation
- `python -m compileall .` completed successfully with 0 errors across `memory/` and `agent/tools/memory.py`.
- Import paths `memory.adapters.chroma`, `memory.embeddings.provider`, and `memory.embeddings.gemini` verified.

### Unit / Mock Validation
- Script [`scratch/verify_phase2.py`](file:///C:/Users/Harsh/.gemini/antigravity-ide/brain/0c6fe8c7-cdc8-43e6-9044-d153652fdb08/scratch/verify_phase2.py) validated:
  - `GeminiEmbeddingProvider` instantiation.
  - `ChromaLongTermAdapter` persistent initialization.
  - `MemoryManager` insertion and semantic retrieval with mock embedding vectors.
  - Registration of `remember_fact` in `ToolRegistry`.

### Integration Validation
- Runtime launcher verifies that `MemoryManager` is instantiated once and injected into both `AgentCore` and `ReasoningEngine`, ensuring zero state divergence.

### Live Validation
- STRUCTURALLY VERIFIED — LIVE QA PENDING. Live vector creation and storage with real Google Gemini embeddings requires an active `GEMINI_API_KEY`.

### Blocked Validation
- Live roundtrips to Google Generative Language Embedding API are blocked in headless offline/credential-less test environments: BLOCKED — ENVIRONMENT LIMITATION.

## Known Limitations
- Vector search latency depends on local ChromaDB disk I/O and embedding network calls.
- Raw multimodal images cannot be persisted to vector storage (textual semantic summaries must be extracted first).

## Deferred Work
- Automatic offline background summarization from `EpisodicMemory` into `LongTermMemory`.
- Local open-source sentence-transformer embedding provider (e.g. `all-MiniLM-L6-v2`) for complete offline air-gapped capability.

## Important Architectural Decisions
- **Decoupled Embedding Interface**: `ChromaLongTermAdapter` depends on `EmbeddingProvider`, not directly on Google SDK or Chroma's internal embedding functions. This allows swapping embedding backends without altering storage code.
- **String Memory IDs**: Migrated memory item IDs from integer autoincrement to string UUIDs to support distributed vector database requirements.

## Regression Considerations
- `MemoryContext.to_prompt_block()` maintains identical formatting for downstream prompt construction.
- If ChromaDB or embedding provider fails, `MemoryManager` logs a warning and returns an empty context rather than crashing the turn.

## Git Checkpoint
- **Checkpoint Tag**: `phase-2-complete`
- **Parent Checkpoint**: `8ee6c3b63a2a0d92fdc97255324a75b90cb926e5` (`phase-1-complete`)
- **Baseline Commit**: `837f5090afc1b31e074ca6f24315ed0d79017183`
- **Type**: Historical documentation checkpoint.
- **Notice**: Checkpoint reconstructed from the current verified repository state and available audit/history artifacts; this commit does not claim to reproduce the original implementation commit.

## Final Verdict
COMPLETE
Memory persistence is fully implemented and structurally verified with persistent ChromaDB storage and Gemini embedding integration.
