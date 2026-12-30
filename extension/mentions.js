// Only the extension-owned tab may navigate the personal Mentions view.
const mentionGrid = '[role="treegrid"][aria-label="Mentions"]';
const mentionEntry = '[role="treeitem"][data-testid="slice-list-item-slice-activities-mentions"]';

function mentionCards(since, hours) {
  const cutoff = Math.max(since, Date.now() - hours * 3600000);
  return all(document, mentionGrid + ' [role="row"]').flatMap(row => {
    const id = row.id.match(/^message-slice-card-MentionsSliceCardItem\|(\d{13})$/)?.[1];
    if (!id || Number(id) < cutoff) return [];
    return [{row, id, label: text(row.querySelector('[id$="-title"]')),
      preview: normalize(text(row.querySelector('[id$="-preview"]')))}];
  });
}

function readMention(profile, card) {
  if (profileName() !== profile || !card.row.isConnected ||
      card.row.getAttribute("aria-selected") !== "true") return;
  const thread = conversation();
  if (!thread) return;
  const items = all(document, '[data-mid]').flatMap(node => {
    const mid = node.dataset.mid;
    if (!/^\d{13}$/.test(mid)) return [];
    const wrapper = node.closest(tid("chat-pane-item")) || node;
    const author = text(wrapper.querySelector('#author-' + mid + ',[data-tid="message-author-name"]'));
    const content = node.querySelector('[data-message-content],' + tid("message-body"));
    if (!author || !content || !visible(content)) return [];
    const body = text(content).slice(0,4000);
    const personal = Boolean(content.querySelector('[aria-label="Mentioned you"],[data-tid="mention-me"]'));
    return [{author, mid, body, personal, ...messageContext(node)}];
  });
  // Activity timestamps can be slightly later than message timestamps.
  const matches = items.filter(m => {
    if (!m.personal || m.author === profile || !m.body || Math.abs(Number(card.id)-Number(m.mid)) > 120000) return false;
    const preview = card.preview.startsWith(m.author + ":") ? card.preview.slice(m.author.length+1).trim() : card.preview;
    const prefix = normalize(m.body).slice(0,32);
    return preview.includes(prefix) || (card.preview.startsWith(m.author + ":") && Math.abs(Number(card.id)-Number(m.mid)) < 5000);
  });
  if (matches.length !== 1) return;
  const target = matches[0];
  // The selected Mentions detail pane is scoped to one conversation.
  const context = conversationContext(items, target, thread, profile, true);
  return {profile, thread, mid:target.mid, author:target.author, body:target.body,
    chat:!thread.endsWith("@thread.tacv2"), bot:false, sender:"", mention:true,
    personal:true, channel:card.label, ...context};
}

function mentionWatcher({profile, since, hours}) {
  const checked = new Map();
  let selected, retryAt = 0;
  return async function scan() {
    const report = (status,rows=[]) => chrome.runtime.sendMessage({watch:true,status,rows});
    if (profileName() !== profile) return report("profile");
    const grid = document.querySelector(mentionGrid);
    if (!grid) {
      const entry = document.querySelector(mentionEntry);
      if (Date.now() >= retryAt && entry && visible(entry)) {
        retryAt = Date.now() + 15000;
        entry.click();
      }
      return report("waiting");
    }
    retryAt = 0;
    const cards = mentionCards(since,hours);
    const now = Date.now();
    for (const id of checked.keys()) if (now-Number(id) > hours*3600000) checked.delete(id);
    if (selected) {
      const card = cards.find(c => c.id === selected.id);
      const item = card && readMention(profile,card);
      if (item) {
        const response = await report("watching",[item]);
        if (response?.accepted) checked.set(card.id,now+90000);
        selected = null;
        return;
      }
      if (now-selected.at < 16000) return report("reading");
      checked.set(selected.id,now+60000);
      selected = null;
      return report("unmatched");
    }
    const next = cards.find(c => !checked.has(c.id)) || cards.find(c => checked.get(c.id) <= now);
    if (next) {
      selected = {id:next.id, at:now};
      if (next.row.getAttribute("aria-selected") !== "true") next.row.click();
      return report("reading");
    }
    return report("watching");
  };
}
