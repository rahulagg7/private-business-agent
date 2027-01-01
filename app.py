"""
Web UI + /ask and /invoices endpoints.

    uvicorn app:app --reload
"""
import threading

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

import agent
import extract

app = FastAPI(title="Private Business Agent")


@app.on_event("startup")
def warm_up():
    # background thread so the server is usable while the model loads
    threading.Thread(target=agent.warm_up, daemon=True).start()


class Query(BaseModel):
    question: str


@app.post("/ask")
def ask(query: Query):
    result = agent.answer(query.question)
    return JSONResponse(result)


@app.post("/ask/stream")
def ask_stream(query: Query):
    # first line is the routing plan as json, the rest is the answer text as it's generated
    return StreamingResponse(agent.answer_stream(query.question), media_type="text/plain")


@app.get("/invoices")
def invoices():
    return JSONResponse(extract.extract_folder("./sample_data"))


@app.get("/", response_class=HTMLResponse)
def home():
    return """
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Private Business Agent</title>
<style>
  body { font-family: -apple-system, system-ui, sans-serif; max-width: 720px; margin: 40px auto; padding: 0 20px; color: #1a1a1a; }
  h1 { font-size: 1.3rem; }
  #log { border: 1px solid #ddd; border-radius: 8px; padding: 16px; min-height: 300px; margin-bottom: 12px; white-space: pre-wrap; }
  .q { font-weight: 600; margin-top: 14px; }
  .a { margin-top: 6px; color: #333; }
  .plan { font-size: 0.8rem; color: #888; margin-top: 4px; }
  form { display: flex; gap: 8px; }
  input { flex: 1; padding: 10px; border-radius: 6px; border: 1px solid #ccc; }
  button { padding: 10px 16px; border-radius: 6px; border: none; background: #111; color: white; cursor: pointer; }
  .hint { font-size: 0.85rem; color: #888; margin-bottom: 16px; }
</style>
</head>
<body>
<h1>Private Business Agent</h1>
<p class="hint">Try: "Which invoices are overdue?", "What did Apex say about invoice 1042?", "When does the CloudHost contract renew?"</p>
<div id="log"></div>
<form id="f">
  <input id="q" placeholder="Ask about invoices, emails, or contracts..." autofocus />
  <button type="submit">Ask</button>
  <button type="button" id="inv">Extract invoices</button>
</form>
<script>
const log = document.getElementById('log');
// textContent, not innerHTML - answers can contain text from documents
function addLine(cls, text) {
  const div = document.createElement('div');
  div.className = cls;
  div.textContent = text;
  log.appendChild(div);
  return div;
}
document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const input = document.getElementById('q');
  const question = input.value;
  if (!question) return;
  addLine('q', `You: ${question}`);
  input.value = '';
  const resp = await fetch('/ask/stream', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({question})
  });
  const planLine = addLine('plan', 'searching...');
  const ans = addLine('a', '');
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buf = '', gotPlan = false;
  while (true) {
    const {done, value} = await reader.read();
    if (done) break;
    buf += decoder.decode(value, {stream: true});
    if (!gotPlan) {
      const nl = buf.indexOf('\\n');
      if (nl < 0) continue;
      planLine.textContent = `routed to: ${JSON.stringify(JSON.parse(buf.slice(0, nl)).plan)}`;
      ans.textContent = 'thinking...';
      buf = buf.slice(nl + 1);
      gotPlan = true;
    }
    if (buf) ans.textContent = buf;
    log.scrollTop = log.scrollHeight;
  }
});
document.getElementById('inv').addEventListener('click', async () => {
  addLine('q', 'Extract invoices');
  const invs = await (await fetch('/invoices')).json();
  if (!invs.length) addLine('a', 'No invoices found.');
  for (const inv of invs) {
    const items = inv.line_items.map(i => `  - ${i.description} x${i.quantity}: ${Number(i.amount || 0).toFixed(2)}`).join('\\n');
    addLine('a',
      `#${inv.invoice_number}  ${inv.vendor} -> ${inv.client}  (${inv.source}, via ${inv.method})\\n` +
      `date ${inv.invoice_date}, due ${inv.due_date}, ${inv.terms}, status ${inv.status}\\n` +
      `${items}\\n` +
      `subtotal ${inv.subtotal}, tax ${inv.tax} (${inv.tax_rate}%), total ${inv.total}\\n` +
      (inv.issues.length ? `CHECK FAILED: ${inv.issues.join('; ')}` : 'checks passed: line items, tax, total, due date'));
  }
  log.scrollTop = log.scrollHeight;
});
</script>
</body>
</html>
"""
