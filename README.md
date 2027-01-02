# private-business-agent

Local AI assistant that answers questions over business documents, email and
QuickBooks data. The LLM (Ollama), embeddings and vector DB all run locally.

## How it works

```
question
   -> router (keyword rules pick quickbooks / email; LLM decides if no rule matches)
   -> docs:       Chroma vector search, all-MiniLM-L6-v2 embeddings
   -> quickbooks: invoices, balances
   -> email:      search
   -> LLM answers from the retrieved context and cites sources
```

If Ollama isn't running, routing falls back to keywords and the app returns
the retrieved context instead of a generated answer.

## Invoice extraction

`extract.py` pulls invoice number, vendor, client, dates, terms, line items,
subtotal, tax and total out of invoice documents. Rule-based parsing runs
first; the local LLM (JSON mode) is only used when that can't find the
invoice number or total. The numbers are then checked in code:

- line items add up to the subtotal
- subtotal + tax = total, and tax matches the tax rate
- due date matches the payment terms (e.g. Net 30)

```bash
python extract.py            # prints JSON for sample_data/
python extract.py --no-llm   # rules only
```

In the web UI, click "Extract invoices", or call `GET /invoices`.

## Files

- `ingest.py` - chunks and indexes .txt/.md/.pdf files into Chroma
- `agent.py` - routing, retrieval, answer generation
- `extract.py` - invoice field extraction + checks
- `tools.py` - QuickBooks and email connectors (mocked for now)
- `app.py` - FastAPI server + simple web UI
- `sample_data/` - test invoices, email, contract
- `tests/` - unit tests (no Ollama or vector DB needed)

## Setup

Use Python 3.14. On 3.15 the install fails for now because `onnxruntime`
(used for embeddings) has no 3.15 build yet.

```bash
pip install -r requirements.txt

# install ollama from https://ollama.com/download
ollama pull llama3.2:3b

python ingest.py
uvicorn app:app --reload
```

Open http://localhost:8000. Answers stream in as the model writes them.

The default model is llama3.2:3b so it runs on a laptop CPU. On a machine
with more memory (e.g. a Mac Studio) a bigger model gives better answers:

```bash
ollama pull llama3.1
$env:OLLAMA_MODEL="llama3.1"   # PowerShell (bash: export OLLAMA_MODEL=llama3.1)
```

Run the tests:

```bash
python -m unittest discover tests
```

Example questions:
- Which invoices are overdue?
- What did Apex say about invoice 1042, and what's the balance?
- When does the CloudHost contract renew and what's the late payment penalty?
