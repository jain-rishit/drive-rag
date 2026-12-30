"use strict";

const $ = id => document.getElementById(id);
const dialog = document.querySelector("dialog");
const mobile = matchMedia("(max-width: 820px)");
let library, pending = false, recent = [], toastTimer;
const samples = {
  "Refund Policy.pdf": ["refund", "What is our refund policy?"],
  "Remote Work.txt": ["house", "How many days can I work remotely each week?"],
  "Travel & Expenses.txt": ["brief", "How much can I spend on meals while traveling?"],
  "Team Onboarding.txt": ["brief", "What should I do on my first day?"],
  "Compliance Handbook.pdf": ["shield", "When do I need to report a compliance issue?"]
};

function element(name, text, className) {
  const node = document.createElement(name);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#i-" + name);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}
function fileIcon(doc) {
  const type = doc.mime_type === "application/pdf" ? "pdf" :
    doc.mime_type === "text/plain" ? "txt" : "doc";
  const img = element("img", "", "file-icon");
  img.src = "/static/" + type + ".svg";
  img.alt = "";
  return img;
}
function button(text, action, className = "plain") {
  const b = element("button", "", className);
  b.type = "button";
  if (text) b.append(element("span", text));
  b.addEventListener("click", action);
  return b;
}
function toast(message) {
  clearTimeout(toastTimer);
  $("toast").textContent = message;
  $("toast").hidden = false;
  toastTimer = setTimeout(() => $("toast").hidden = true, 3300);
}
function notice(message) {
  $("notice").hidden = !message;
  $("notice").textContent = message;
}
async function request(path, data) {
  const options = data ? {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)
  } : {};
  const res = await fetch(path, options);
  if (!res.ok) {
    const detail = (await res.json().catch(() => ({}))).detail;
    throw new Error(typeof detail === "string" ? detail : "Request failed (" + res.status + "). Please retry.");
  }
  return res.json();
}
function toggleSidebar(open) {
  document.body.classList.toggle("collapsed", !open && !mobile.matches);
  document.body.classList.toggle("expanded", open && mobile.matches);
  document.querySelector("main").inert = mobile.matches && open;
}
function syncTime() {
  const date = library?.synced_at;
  $("last-sync").classList.toggle("ready", !!date);
  if (!date) {
    $("last-sync").textContent = "Not synced";
    return;
  }
  const minutes = Math.floor((Date.now() - Date.parse(date)) / 60000);
  const elapsed = minutes < 1 ? "just now" : minutes < 60 ? minutes + "m ago" :
    minutes < 1440 ? Math.floor(minutes / 60) + "h ago" : Math.floor(minutes / 1440) + "d ago";
  $("last-sync").textContent = "Synced " + elapsed;
  $("last-sync").title = new Date(date).toLocaleString();
}
function showFiles() {
  const term = $("search").value.trim().toLowerCase();
  const files = library.documents.filter(d => d.file_name.toLowerCase().includes(term));
  $("files").replaceChildren();
  for (const doc of files) {
    const selected = $("filter").value === doc.doc_id;
    const item = button(doc.file_name, () => {
      if (pending) return;
      $("filter").value = selected ? "" : doc.doc_id;
      reset(false);
    });
    item.title = selected ? "Search all documents" : "Ask about " + doc.file_name;
    item.setAttribute("aria-pressed", selected);
    item.classList.toggle("active", selected);
    item.prepend(fileIcon(doc));
    $("files").append(item);
  }
  if (!files.length) $("files").append(element("p", term ? "No matches" : "No documents indexed"));
}
function suggestions() {
  const selected = $("filter").value;
  const questions = Object.entries(samples)
    .filter(([id]) => (!selected || selected === id) && library.documents.some(d => d.doc_id === id))
    .slice(0, 3);
  $("examples").hidden = library.mode !== "sample" || !questions.length || $("hero").hidden;
  $("prompts").replaceChildren();
  for (const [, [symbol, text]] of questions) {
    const prompt = button(text, () => {
      $("query").value = text;
      $("composer").requestSubmit();
    });
    prompt.prepend(icon(symbol));
    prompt.append(icon("open"));
    $("prompts").append(prompt);
  }
}
function scope() {
  $("selection").textContent = $("filter").selectedOptions[0]?.textContent || "All documents";
  showFiles();
  suggestions();
}
function resize() {
  const area = $("query");
  area.style.height = "auto";
  area.style.height = Math.min(150, area.scrollHeight) + "px";
  $("send").disabled = pending || !area.value.trim() || !library?.documents.length;
}
async function refresh() {
  library = await request("/library");
  const sample = library.mode === "sample";
  const total = library.documents.length;
  const selected = $("filter").value;
  $("library").textContent = sample ? "Sample library" : "Google Drive";
  $("connect").querySelector("span").textContent = sample ? "Connect Google Drive" : "Google Drive settings";
  $("count").textContent = total;
  $("filter").replaceChildren(new Option("All documents", ""));
  for (const doc of library.documents) $("filter").add(new Option(doc.file_name, doc.doc_id));
  if (library.documents.some(doc => doc.doc_id === selected)) $("filter").value = selected;
  $("description").textContent = total ? "Get answers with sources from your documents." :
    "Sync your library to start asking questions.";
  $("privacy").textContent = "Answers generated with Ollama";
  const problems = library.issues.map(issue => issue.file_name + " — " + issue.reason);
  notice([library.message, ...problems].filter(Boolean).join("\n"));
  syncTime();
  scope();
  resize();
}
function lockUI(busy) {
  pending = busy;
  $("sync").disabled = $("new").disabled = $("filter").disabled = busy;
  $("send").disabled = busy || !$("query").value.trim() || !library?.documents.length;
}
async function sync() {
  lockUI(true);
  $("sync").querySelector("span").textContent = "Syncing";
  try {
    const status = await request("/sync-drive", {});
    if (status.indexed || status.deleted || status.failed.length) {
      recent = [];
      reset(true, false, true);
    }
    await refresh();
    toast(status.indexed + " indexed · " + status.unchanged + " unchanged · " +
      status.deleted + " removed" + (status.failed.length ? " · " + status.failed.length + " failed" : ""));
  } catch (error) {
    notice(error.message);
  } finally {
    lockUI(false);
    $("sync").querySelector("span").textContent = "Sync";
  }
}
function showDialog(title, ...children) {
  $("dialog-title").textContent = title;
  $("details").replaceChildren(...children);
  dialog.showModal();
}
function source(citation) {
  const page = citation.page ? "Page " + citation.page : "Passage " + (citation.position + 1);
  const items = [element("small", page + " · " + (citation.source === "gdrive" ? "Google Drive" : "Sample library")),
    element("blockquote", citation.excerpt)];
  if (citation.source === "gdrive") {
    const link = element("a", "Open in Google Drive ↗");
    link.href = "https://drive.google.com/open?id=" + encodeURIComponent(citation.doc_id);
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    items.push(link);
  }
  showDialog(citation.file_name, ...items);
}
function historyList(active) {
  $("recents").hidden = !recent.length;
  $("history").replaceChildren();
  for (const item of recent) {
    const link = button(item.query, () => {
      if (pending) return;
      $("filter").value = item.filter;
      scope();
      render(item);
      if (mobile.matches) toggleSidebar(false);
    });
    link.title = item.query;
    link.prepend(icon("chat"));
    link.classList.toggle("active", item === active);
    $("history").append(link);
  }
}
function render(item) {
  const area = $("answer");
  $("hero").hidden = $("examples").hidden = true;
  area.hidden = false;
  area.replaceChildren(element("h1", item.query));
  $("workspace").scrollTop = 0;
  historyList(item);
  if (!item.result) {
    area.append(element("p", item.error || "Reading your documents…", item.error ? "" : "pending"));
    return;
  }
  const result = item.result;
  const byline = element("div", "Folio", "byline");
  const mark = element("img");
  mark.src = "/static/folio.svg";
  mark.alt = "";
  byline.prepend(mark);
  const copy = button("", async () => {
    try {
      await navigator.clipboard.writeText(result.answer + (result.sources.length ? "\n\n" + result.sources.join(", ") : ""));
      toast("Answer copied");
    } catch {
      toast("Could not copy. Select the answer to copy it.");
    }
  }, "plain icon");
  copy.append(icon("copy"));
  copy.setAttribute("aria-label", "Copy answer and sources");
  copy.title = "Copy answer and sources";
  byline.append(copy);
  area.append(byline, element("p", result.answer));
  if (result.citations.length) {
    const links = element("div", "", "sources");
    for (const cite of result.citations) {
      const doc = library.documents.find(d => d.doc_id === cite.doc_id);
      const label = cite.file_name + (cite.page ? " · p. " + cite.page : "");
      const b = button(label, () => source(cite), "source");
      if (doc) b.prepend(fileIcon(doc));
      b.append(icon("open"));
      links.append(b);
    }
    area.append(element("h3", result.citations.length === 1 ? "Source" : "Sources"), links);
  }
}
async function ask(event) {
  event.preventDefault();
  const query = $("query").value.trim();
  if (!query || pending || !library?.documents.length) return;
  const item = {query, filter: $("filter").value};
  lockUI(true);
  $("query").value = "";
  $("query").blur();
  resize();
  render(item);
  try {
    item.result = await request("/ask", {query, filters: item.filter ? {doc_id: item.filter} : {}});
    recent = [item, ...recent.filter(r => r.query !== query || r.filter !== item.filter)].slice(0, 15);
  } catch (error) {
    item.error = error.message;
    if (!$("query").value) $("query").value = query;
  } finally {
    lockUI(false);
    render(item);
    resize();
  }
}
function reset(clear, focus = true, force = false) {
  if ((pending && !force) || !library) return;
  if (clear) $("filter").value = "";
  $("query").value = "";
  $("answer").hidden = true;
  $("hero").hidden = false;
  $("workspace").scrollTop = 0;
  scope();
  historyList();
  if (mobile.matches) toggleSidebar(false);
  resize();
  if (focus) $("query").focus();
}
function driveSetup() {
  const steps = element("ol");
  for (const text of [
    "Enable Google Drive API in Google Cloud and create a Desktop OAuth client. See the README for the setup links.",
    "Save its JSON as secrets/desktop-client.json in the project directory and run the command below.",
    "Approve read-only Drive access in the browser. Paste the folder link in your terminal, restart Folio and click Sync."
  ]) steps.append(element("li", text));
  showDialog("Connect Google Drive", steps,
    element("pre", "uv run python -m scripts.connect_drive"),
    element("p", "Google grants read access across Drive. Folio indexes your chosen folder and its subfolders. The README also covers service account setup."));
}
function help() {
  const docs = element("a", "Explore the API ↗");
  docs.href = "/docs"; docs.target = "_blank"; docs.rel = "noopener";
  showDialog("Help & settings",
    element("p", "Ask a complete question each time. Select a document to narrow your search. Click a source under an answer to read the passage."),
    element("p", "Recent questions stay in this tab until you reload. Press ⌘ K or Ctrl K to start a new question."),
    element("p", "Ollama model · " + (library?.model || "unavailable")),
    element("p", "Edit .env and restart the server to change the model or Drive connection."),
    docs, button("Google Drive setup", driveSetup, "primary"));
}
$("sync").onclick = sync;
$("new").onclick = () => reset(true);
$("help").onclick = help;
$("connect").onclick = driveSetup;
$("dismiss").onclick = () => dialog.close();
$("open-sidebar").onclick = () => toggleSidebar(true);
$("close-sidebar").onclick = $("shade").onclick = () => toggleSidebar(false);
mobile.onchange = () => toggleSidebar(!mobile.matches);
$("filter").onchange = scope;
$("find").onclick = () => {
  $("search").hidden = !$("search").hidden;
  $("search").value = "";
  if (!$("search").hidden) $("search").focus();
  if (library) showFiles();
};
$("search").oninput = showFiles;
$("composer").onsubmit = ask;
$("query").oninput = resize;
$("query").onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
};
document.addEventListener("keydown", event => {
  if (dialog.open) return;
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    reset(true);
  } else if (event.key === "Escape" && mobile.matches) toggleSidebar(false);
});
refresh().catch(error => notice(error.message));
setInterval(syncTime, 30000);
