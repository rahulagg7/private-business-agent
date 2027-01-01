"""
Routes a question to docs / quickbooks / email, collects context, asks the LLM.
"""
import json
import os
from datetime import date
import requests

import compat  # noqa: F401  (must come before chromadb)
import chromadb
from chromadb.errors import NotFoundError
from chromadb.utils import embedding_functions

import tools

OLLAMA_URL = "http://localhost:11434/api/generate"
# llama3.2:3b is fast enough on a laptop CPU; on a Mac Studio use a bigger
# model, e.g. OLLAMA_MODEL=llama3.1
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:3b")
# first call has to load the model into memory, which can take a minute on CPU
OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "300"))
MAX_ANSWER_TOKENS = 200

ROUTER_PROMPT = """You are a routing assistant for a business AI system.
Given the user's question, decide which data sources are needed.
Respond with ONLY a JSON object, no other text, in this exact shape:
{{"use_docs": true/false, "use_quickbooks": true/false, "use_email": true/false}}

Question: {question}
"""

ANSWER_PROMPT = """You are a private business assistant running locally for a small business.
Answer the question using ONLY the context provided below. If the context doesn't
contain the answer, say so plainly rather than guessing. Today's date is {today}.

Context:
{context}

Question: {question}

Answer concisely and cite which document or system each fact came from.
"""

NO_LLM_MSG = (
    "[Couldn't get an answer from Ollama at localhost:11434. Make sure it's running and "
    "the model is pulled (`ollama pull {model}`). Showing the retrieved context instead:]\n\n"
)


def _payload(prompt, fmt=None, stream=False, max_tokens=None):
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "stream": stream,
        "keep_alive": "30m",  # keep the model loaded between questions
    }
    if max_tokens:
        payload["options"] = {"num_predict": max_tokens}
    if fmt:
        payload["format"] = fmt  # "json" makes ollama return valid json
    return payload


def call_ollama(prompt: str, fmt: str = None, max_tokens: int = None) -> str:
    try:
        resp = requests.post(OLLAMA_URL, json=_payload(prompt, fmt, max_tokens=max_tokens), timeout=OLLAMA_TIMEOUT)
        resp.raise_for_status()
        return resp.json().get("response", "").strip()
    except requests.exceptions.RequestException:
        # ollama down, model not pulled (404), timeout
        return "__NO_LLM__"


def stream_ollama(prompt: str):
    """Yield the answer piece by piece as the model writes it."""
    try:
        with requests.post(OLLAMA_URL, json=_payload(prompt, stream=True, max_tokens=MAX_ANSWER_TOKENS), stream=True, timeout=OLLAMA_TIMEOUT) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if line:
                    chunk = json.loads(line)
                    yield chunk.get("response", "")
                    if chunk.get("done"):
                        break
    except requests.exceptions.RequestException:
        yield "__NO_LLM__"


def keyword_route(question: str) -> dict:
    q = question.lower()
    return {
        # doc search is local and fast, so always include it
        "use_docs": True,
        "use_quickbooks": any(w in q for w in ["overdue", "balance", "cash", "paid", "outstanding", "owe", "quickbooks"]),
        "use_email": any(w in q for w in ["email", "reminder", "wrote", "sent", "said", "say"]),
    }


def route_query(question: str) -> dict:
    # keyword rules first: instant and predictable. only ask the LLM (an extra
    # model call) when no rule matched, e.g. an oddly phrased question
    plan = keyword_route(question)
    if plan["use_quickbooks"] or plan["use_email"]:
        return plan
    raw = call_ollama(ROUTER_PROMPT.format(question=question), fmt="json")
    try:
        llm_plan = json.loads(raw)
    except json.JSONDecodeError:
        return plan
    plan["use_quickbooks"] = bool(llm_plan.get("use_quickbooks"))
    plan["use_email"] = bool(llm_plan.get("use_email"))
    return plan


# loading the embedding model is slow, so keep one collection per db/name
_collections = {}


def _get_collection(db_path: str, collection_name: str):
    key = (db_path, collection_name)
    if key not in _collections:
        embed_fn = embedding_functions.DefaultEmbeddingFunction()  # all-MiniLM-L6-v2 via onnxruntime
        client = chromadb.PersistentClient(path=db_path)
        try:
            _collections[key] = client.get_collection(name=collection_name, embedding_function=embed_fn)
        except (NotFoundError, ValueError):
            # not ingested yet. don't cache, so it picks it up after ingest.py runs
            return None
    return _collections[key]


def search_docs(question: str, db_path="./chroma_db", collection_name="business_docs", n_results=3):
    collection = _get_collection(db_path, collection_name)
    if collection is None:
        return []
    results = collection.query(query_texts=[question], n_results=n_results)
    hits = []
    for doc, meta in zip(results["documents"][0], results["metadatas"][0]):
        hits.append({"source": meta["source"], "text": doc})
    return hits


def warm_up():
    # load the embedding model and the LLM up front so the first question isn't slow
    _get_collection("./chroma_db", "business_docs")
    call_ollama("Reply with OK.")


def gather_context(question: str):
    plan = route_query(question)
    context_parts = []

    if plan.get("use_docs"):
        for hit in search_docs(question):
            context_parts.append(f"[Document: {hit['source']}]\n{hit['text']}")

    if plan.get("use_quickbooks"):
        overdue = tools.get_overdue_invoices()
        cash = tools.get_cash_position_summary()
        context_parts.append(f"[QuickBooks: Overdue invoices]\n{json.dumps(overdue)}")
        context_parts.append(f"[QuickBooks: Cash position]\n{json.dumps(cash)}")

    if plan.get("use_email"):
        seen = set()
        for kw in ["invoice", "reminder", "payment"]:
            for email in tools.search_emails(kw):
                key = (email["from"], email["date"], email["subject"])
                if key in seen:
                    continue
                seen.add(key)
                context_parts.append(f"[Email from {email['from']} on {email['date']}]\n{email['subject']}: {email['snippet']}")

    context = "\n\n".join(context_parts) if context_parts else "No matching context found."
    prompt = ANSWER_PROMPT.format(context=context, question=question, today=date.today().isoformat())
    return plan, context_parts, context, prompt


def answer(question: str) -> dict:
    plan, context_parts, context, prompt = gather_context(question)
    final = call_ollama(prompt, max_tokens=MAX_ANSWER_TOKENS)
    if final == "__NO_LLM__":
        final = NO_LLM_MSG.format(model=OLLAMA_MODEL) + context
    return {"plan": plan, "context": context_parts, "answer": final}


def answer_stream(question: str):
    """Same as answer(), but yields the plan first (as a JSON line) then the answer text."""
    plan, context_parts, context, prompt = gather_context(question)
    yield json.dumps({"plan": plan}) + "\n"
    for piece in stream_ollama(prompt):
        if piece == "__NO_LLM__":
            yield NO_LLM_MSG.format(model=OLLAMA_MODEL) + context
            return
        yield piece
