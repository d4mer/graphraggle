from .keywords import attach_keywords, prepare_keywords
from .lightrag_client import client


PROMPTS = {
    "summary": "Create a concise grounded summary from the retrieved context.",
    "memo": "Draft a professional memo grounded only in the retrieved context.",
    "report": "Draft a structured report grounded only in the retrieved context.",
    "proposal": "Draft a proposal grounded only in the retrieved context.",
    "policy": "Draft a policy document grounded only in the retrieved context.",
    "brief": "Draft a concise brief grounded only in the retrieved context.",
    "draft": "Draft a document grounded only in the retrieved context.",
}


async def generate_document(query: str, document_type: str) -> dict:
    # Issue-08 keyword fix, third door (2026-12-03): this retrieval asks in `hybrid`,
    # which is a mode where LightRAG extracts keywords itself, so it needs the same
    # gateway-supplied keywords as the bridge and the /query door. The generation call
    # below stays in `bypass` mode and needs none.
    retrieval_payload: dict = {
        "query": query,
        "mode": "hybrid",
        "include_references": True,
        "include_chunk_content": True,
    }
    attach_keywords(retrieval_payload, await prepare_keywords(query, mode="hybrid"))
    retrieval = await client.post_json("/query", retrieval_payload)
    references = retrieval.get("references", [])
    context_parts: list[str] = []
    for ref in references:
        file_path = ref.get("file_path", "")
        content = ref.get("content") or []
        joined = "\n\n".join(content)
        if joined:
            context_parts.append(f"Source: {file_path}\n{joined}")
    context = "\n\n".join(context_parts) if context_parts else retrieval.get("response", "")
    prompt = (
        f"{PROMPTS[document_type]}\n\n"
        f"User request:\n{query}\n\n"
        f"Context:\n{context}\n\n"
        "Return only the requested document."
    )
    llm = await client.post_json(
        "/query",
        {
            "query": prompt,
            "mode": "bypass",
            "include_references": False,
        },
    )
    return {
        "document_type": document_type,
        "title": document_type.title(),
        "document": llm.get("response", ""),
        "citations": references,
    }
