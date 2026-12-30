let editing = false;
let generating = false;
const draft = document.querySelector("#draft");
const copy = document.querySelector("#copy");
const rewrite = document.querySelector("#rewrite");
const feedback = document.querySelector("#feedback");
const notice = document.querySelector("#draft-status");
const readDraft = () => (draft.value ?? draft.textContent).trim();

async function copyReply(element, reply) {
  if (!reply) {
    notice.textContent = "The draft is empty.";
    return;
  }
  try {
    await navigator.clipboard.writeText(reply);
    notice.textContent = "Copied to clipboard.";
  } catch {
    if (element.select) element.select();
    else window.getSelection().selectAllChildren(element);
    notice.textContent = "Draft selected. Press ⌘C or Ctrl+C to copy.";
  }
}
copy?.addEventListener("click", () => copyReply(draft, readDraft()));
document.querySelector("#copy-suggestion")?.addEventListener("click", () => {
  const suggestion = document.querySelector("#suggestion");
  copyReply(suggestion, suggestion.textContent);
});

const investigate = document.querySelector("#investigate");
investigate?.addEventListener("click", () => regenerate(true));

async function regenerate(investigating = false) {
  if (investigating && (feedback.value || (edit && !draft.readOnly))) {
    notice.textContent = "Save or cancel edits and clear rewrite instructions first.";
    return;
  }
  if (generating) return;
  const form = rewrite.form;
  const data = new FormData(form);
  data.set("revision", rewrite.dataset.revision);
  data.set("feedback", feedback.value);
  generating = true;
  const controls = [...form.querySelectorAll("button, textarea, #feedback")];
  controls.forEach(control => { control.disabled = true; });
  const button = investigating ? investigate : rewrite;
  button.textContent = investigating ? "Investigating…" : "Generating…";
  notice.textContent = investigating ? "Checking fresh evidence. Your draft will stay unchanged." : "Rewriting with the existing evidence…";
  try {
    const response = await fetch(button.dataset.url, {method: "POST", body: data});
    if (response.status === 409) {
      notice.textContent = "This item changed. Refresh before trying again.";
      return;
    }
    if (!response.ok) throw new Error();
    if (investigating) { location.reload(); return; }
    const result = await response.json();
    if (draft.tagName === "TEXTAREA") draft.value = result.draft;
    else draft.textContent = result.draft;
    rewrite.dataset.revision = result.revision;
    if (edit) setSaved(result);
    feedback.value = "";
    editing = false;
    notice.textContent = "New draft saved locally.";
  } catch {
    notice.textContent = "Could not refresh the draft. The previous text is still shown.";
  } finally {
    controls.forEach(control => { control.disabled = false; });
    button.textContent = investigating ? "Investigate again" : "Regenerate";
    generating = false;
  }
}

rewrite?.addEventListener("click", () => regenerate());
// Enter in the style field must never submit the review form.
feedback?.addEventListener("keydown", event => {
  if (event.key === "Enter") {
    event.preventDefault();
    if (!event.isComposing) regenerate();
  }
});
const filter = document.querySelector("#filter");
const selectedItem = document.querySelector(".item[aria-current]");
if (selectedItem && selectedItem.offsetHeight) {
  const list = selectedItem.parentElement;
  const bottom = selectedItem.getBoundingClientRect().bottom - list.getBoundingClientRect().bottom;
  if (bottom > 0) list.scrollTop += bottom;
}
filter?.addEventListener("input", () => {
  const query = filter.value.trim().toLowerCase();
  let matches = 0;
  for (const item of document.querySelectorAll(".item")) {
    item.hidden = !item.textContent.toLowerCase().includes(query);
    if (!item.hidden) matches++;
  }
  document.querySelector("#no-results").hidden = matches > 0;
});
document.addEventListener("input", event => { if (!filter || event.target !== filter) editing = true; });
const canRefresh = () => !editing && !generating && !filter?.value && !confirmation?.open &&
  !document.hidden && !document.querySelector("textarea:focus, #feedback:focus, details[open], #filter:focus");
let checking = false;
async function checkActivity() {
  if (checking || document.hidden) return;
  checking = true;
  try {
    const response = await fetch("/activity", {cache:"no-store"});
    if (!response.ok) return;
    const activity = await response.json();
    document.querySelector("#health").textContent = activity.health;
    if (activity.questions !== document.body.dataset.questions && canRefresh()) location.reload();
  } catch { /* Retry after a local server restart. */ }
  finally { checking = false; }
}
setInterval(checkActivity, 3000);
document.addEventListener("visibilitychange", checkActivity);
setInterval(() => { if (canRefresh()) location.reload(); }, 60000);

const edit = document.querySelector("#edit");
const cancelEdit = document.querySelector("#cancel-edit");
const approve = document.querySelector("#approve");
const confirmation = document.querySelector("#confirmation");
const preview = document.querySelector("#preview");

function setSaved(result) {
  draft.value = draft.defaultValue = result.draft;
  edit.dataset.revision = result.revision;
  if (rewrite) rewrite.dataset.revision = result.revision;
  draft.readOnly = true;
  edit.textContent = "Edit";
  cancelEdit.hidden = true;
  editing = Boolean(feedback?.value);
}

async function submitDraft(action, text) {
  if (generating || !text || text.length > 1000) {
    notice.textContent = "Enter a reply of 1–1,000 characters.";
    return;
  }
  const sending = action === "confirm_send";
  const data = new FormData(edit.form);
  data.set("draft", text);
  data.set("revision", edit.dataset.revision);
  data.set("action", action);
  generating = true;
  const controls = [...edit.form.querySelectorAll("button, textarea, #feedback")];
  controls.forEach(control => { control.disabled = true; });
  notice.textContent = sending ? "Looking for the original message in Teams…" : "Saving…";
  try {
    const response = await fetch(edit.dataset.url, {method: "POST", body: data});
    if (response.status === 409) {
      notice.textContent = "The draft changed or is no longer available. Refresh to check it.";
      return;
    }
    if (!response.ok) throw new Error();
    const result = await response.json();
    if (!sending) {
      setSaved(result);
      notice.textContent = "Saved locally. Nothing sent.";
    } else if (result.status === "sent") {
      location.assign("/?tab=History&id=" + edit.dataset.url.split("/").pop());
    } else if (result.status === "check") {
      location.reload();
    } else {
      setSaved(result);
      editing = true;
      notice.textContent = "Not sent. " + (result.failure || "Open the original message in Teams and check the extension.");
    }
  } catch {
    notice.textContent = sending ? "Delivery unknown. Check Teams before replying. Refresh to check status." : "Could not save. Your changes are still shown.";
    if (sending) { approve.hidden = true; editing = true; }
  } finally {
    controls.forEach(control => { control.disabled = false; });
    generating = false;
  }
}

edit?.addEventListener("click", () => {
  if (!draft.readOnly) return submitDraft("save", readDraft());
  editing = true;
  draft.readOnly = false;
  draft.focus();
  edit.textContent = "Save edit";
  cancelEdit.hidden = false;
  notice.textContent = "Editing locally. Save or preview your changes before sending.";
});
cancelEdit?.addEventListener("click", () => {
  setSaved({draft: draft.defaultValue, revision: edit.dataset.revision});
  notice.textContent = "";
});
approve?.addEventListener("click", () => {
  const reply = readDraft();
  if (!reply || reply.length > 1000) {
    notice.textContent = "Enter a reply of 1–1,000 characters.";
    return;
  }
  preview.textContent = reply;
  confirmation.showModal();
});
document.querySelector("#cancel-send")?.addEventListener("click", () => confirmation.close());
document.querySelector("#confirm-send")?.addEventListener("click", () => {
  if (!confirmation.open || preview.textContent !== readDraft()) return;
  confirmation.close();
  return submitDraft("confirm_send", preview.textContent);
});
