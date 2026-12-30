const tid = name => '[data-tid="' + name + '"]';
const visible = node => node.getClientRects().length > 0;
const all = (root, selector) => [...root.querySelectorAll(selector)].filter(visible);
const text = node => (node?.innerText || "").trim();
const normalize = value => value.replace(/\s+/g, " ").trim();
const editorSelector = '[contenteditable="true"][data-tid="ckeditor"]';
const channelSelector = '[data-tid="channel-pane-message"][data-mid]';
const chatSelector = '[data-tid="chat-pane-message"][data-mid], [data-tid="chat-pane-item"][data-mid]';

function profileName() {
  const avatar = document.querySelector(tid("me-control-avatar"));
  return avatar?.getAttribute("aria-label")?.match(/^Profile picture of (.+?)\.?$/)?.[1];
}

function conversation() {
  const ids = new Set(all(document, tid("entity-header") + " [data-track-thread-id]")
    .map(node => node.dataset.trackThreadId).filter(Boolean));
  if (ids.size === 1) return [...ids][0];
  const send = all(document, tid("sendMessageCommands-send") + "[data-track-thread-id]");
  if (!ids.size && send.length === 1) return send[0].dataset.trackThreadId;
  return "";
}

function conversationContext(items, target, thread, profile, isolated = false) {
  const channel = thread.endsWith("@thread.tacv2");
  const limit = thread.endsWith("@unq.gbl.spaces") ? 10 : 15;
  const peers = items.filter(m => m.mid !== target.mid && m.scope === target.scope &&
    (!channel || (target.root ? m.root === target.root : isolated && !m.root)))
    .sort((a,b) => Number(a.mid) - Number(b.mid));
  const before = peers.filter(m => m.mid < target.mid);
  const recent = channel && before.length > limit
    ? [before[0], ...before.slice(1-limit)] : before.slice(-limit);
  const later = peers.filter(m => m.mid > target.mid);
  const line = m => (m.author.slice(0,80) + " · " + m.body).slice(0,600);
  return {
    earlier: recent.map(line),
    quoted: target.quoted || "",
    later: later.filter(m => m.author !== profile).slice(0,6).map(line),
    replies: later.filter(m => m.author === profile).slice(0,6).map(m => m.body.slice(0,600))
  };
}

function messageContext(node) {
  const quote = node.querySelector('blockquote,[data-tid="forward-message-card"],[data-tid="quoted-reply"]');
  return {
    scope: node.closest(tid("message-pane-list-runway")),
    root: node.closest("[data-reply-chain-id]")?.dataset.replyChainId,
    quoted: text(quote).slice(0,4000)
  };
}

function snapshot(profile, targetId) {
  if (profileName() !== profile) return {status: "profile", rows: []};
  const thread = conversation();
  if (!thread) return {status: "empty", rows: []};
  const rows = [], items = [];
  for (const node of all(document, channelSelector + "," + chatSelector)) {
    const mid = node.dataset.mid;
    if (!/^\d{13}$/.test(mid)) continue;
    if (targetId && targetId !== mid) continue;
    const chat = targetId ? !thread.endsWith("@thread.tacv2") : !node.matches(channelSelector);
    const content = node.querySelector(tid("message-body") + ",[data-message-content]");
    const wrapper = node.matches(channelSelector) ? node : node.closest(tid("chat-pane-item"));
    if (!wrapper) continue;
    const author = text(wrapper.querySelector('#author-' + mid + ',[data-tid="message-author-name"]'));
    const body = text(content);
    if (!body || !author || !visible(content)) continue;
    const target = {author, mid, body, ...messageContext(node)};
    items.push(target);
    if (author === profile) continue;
    const bot = /\bbot\b/i.test(node.querySelector(tid("app-profile-card-trigger"))?.getAttribute("aria-label") || "");
    const sender = bot ? node.querySelector(tid("app-profile-card-trigger") + " [userid]")?.getAttribute("userid") || "" : "";
    const mention = all(content, '[data-tid*="mention"],[itemtype*="Mention"],[data-mention-id]')
      .some(link => text(link).replace(/^@/, "") === profile || link.dataset.tid === "mention-me")
      || body.includes("@" + profile) || body.startsWith(profile + " ");
    if (targetId && body.length > 4000) continue;
    rows.push({target, profile, thread, mid, chat, bot, sender, author, body: body.slice(0, 4000), mention});
  }
  return {status: rows.length ? "ok" : "empty", rows: rows.slice(-30).map(({target,...row}) =>
    row.bot || (!row.mention && !thread.endsWith("@unq.gbl.spaces")) ? row :
      {...row, ...conversationContext(items, target, thread, profile)})};
}

async function until(read, timeout = 3000) {
  const end = Date.now() + timeout;
  do {
    const value = read();
    if (value) return value;
    await new Promise(resolve => setTimeout(resolve, 120));
  } while (Date.now() < end);
  throw new Error("Teams control unavailable");
}

function sameSource(row, approved = false) {
  const matches = snapshot(row.profile, approved ? row.mid : undefined).rows.filter(r => r.mid === row.mid);
  return matches.length === 1 && JSON.stringify(matches[0]) === JSON.stringify(row);
}

async function fillReply(editor, value) {
  editor.focus();
  const empty = () => document.activeElement === editor && editor.isConnected &&
    !text(editor) && !editor.querySelector("img, a, [contenteditable=false]");
  if (!empty()) return false;

  // Place the caret before the filler in a newly opened CKEditor paragraph.
  const selection = document.getSelection();
  if (!selection) return false;
  selection.collapse(editor.querySelector("p") || editor, 0);
  if (!empty() || !editor.contains(selection.anchorNode)) return false;

  // Let CKEditor update its model. A successful insertText alone can be
  // rolled back on the next render. Never repeat a consumed paste.
  const data = new DataTransfer();
  data.setData("text/plain", value);
  const unhandled = editor.dispatchEvent(new ClipboardEvent("paste", {
    clipboardData: data, bubbles: true, cancelable: true, composed: true
  }));
  await new Promise(resolve => setTimeout(resolve, 150));
  if (unhandled && empty() && editor.contains(selection.anchorNode) &&
      editor.contains(selection.focusNode) && selection.isCollapsed) {
    document.execCommand("insertText", false, value);
  }
  await until(() => text(editor), 1500);
  await new Promise(resolve => setTimeout(resolve, 200));
  return document.activeElement === editor && Boolean(text(editor));
}

async function deliver(job, row) {
  if (!row || !sameSource(row, job.approved) || !job.text.trim() || job.text.length > 1000) return false;
  const roots = all(document, job.approved ? channelSelector + "," + chatSelector : row.chat ? chatSelector : channelSelector)
    .filter(n => n.dataset.mid === row.mid);
  if (roots.length !== 1) return false;
  const root = roots[0];
  let scope = row.chat ? root.closest(tid("message-pane-layout")) : root;
  if (!scope || (job.approved && Date.now() >= job.expires)) return false;
  if (row.chat && scope.querySelector(tid("sendMessageCommands-send"))?.dataset.trackThreadId !== row.thread) return false;
  if (!row.chat) {
    if (job.alert && !row.bot) return false;
    const reply = all(root, tid("quick-reply-placeholder-reply"));
    const editors = all(root, editorSelector);
    if (job.approved && root.matches(channelSelector) && editors.length) {
      // Teams removes the placeholder while the inline composer is open.
      if (editors.length !== 1) return false;
      const box = editors[0].closest(tid("post-message-quick-reply"));
      if (!box || box.closest(channelSelector) !== root) return false;
      scope = box;
    } else if (reply.length === 1 && !editors.length) {
      if (job.alert && !job.approved && (all(root, tid("message-body")).length !== 1 ||
          all(root, '[data-tid*="replies"],[data-tid*="reply-count"]').length ||
          Date.now() - Number(row.mid) > 1800000)) return false;
      reply[0].click();
    } else if (job.approved) {
      // A channel in the chat layout must never use the main composer.
      const chain = root.closest("[data-reply-chain-id]")?.dataset.replyChainId || row.mid;
      if (!/^\d{13}$/.test(chain)) return false;
      const panel = () => {
        const matches = all(document, '[data-reply-chain-id="' + chain + '"]')
          .filter(n => all(n, editorSelector).length === 1 &&
            all(n, "[data-mid]").some(m => m.dataset.mid === row.mid));
        return matches.length === 1 && matches[0];
      };
      if (!panel()) {
        const controls = all(root.closest(tid("chat-pane-item")) || root,
          '[aria-label="Reply in thread"],[aria-label="Reply to thread"],[data-tid="reply-in-thread"]');
        if (controls.length !== 1) return false;
        controls[0].click();
      }
      scope = await until(panel);
    } else return false;
  }
  const editor = await until(() => {
    const editors = all(scope, editorSelector);
    return editors.length === 1 && editors[0];
  });
  if (!sameSource(row, job.approved)) return false;
  if (text(editor) || editor.querySelector("img, a, [contenteditable=false]")) {
    job.failure = "occupied";
    return false;
  }
  if (job.approved && Date.now() >= job.expires) return false;
  const history = !row.chat && root.matches(channelSelector) ? root : scope;
  const messages = () => all(history, tid("message-body") + ",[data-message-content]").filter(n => normalize(text(n)) === normalize(job.text));
  if (job.approved && !row.chat && messages().length) {
    job.failure = "verify";
    return false;
  }
  job.failure = "insert";
  if (!await fillReply(editor, job.text)) return false;
  job.failure = "verify";
  const send = await until(() => {
    const buttons = all(scope, tid("sendMessageCommands-send"));
    return buttons.length === 1 && !buttons[0].disabled && buttons[0];
  });
  if (job.approved && (Date.now() >= job.expires || !scope.contains(send) ||
      !send.isConnected || editor.querySelector("img, [contenteditable=false]") ||
      ((row.chat || send.dataset.trackThreadId) && send.dataset.trackThreadId !== row.thread))) return false;
  if (document.activeElement !== editor || !root.isConnected || !sameSource(row, job.approved) || !scope.contains(editor) ||
      normalize(text(editor)) !== normalize(job.text)) return false;
  const before = new Set(messages());
  if (job.approved && !row.chat && before.size) return false;
  job.attempted = true;
  send.click();
  return until(() => conversation() === row.thread && messages().some(n => !before.has(n))
    && (!editor.isConnected || !text(editor)), 7000);
}

async function poll(profile, approvalOnly = false) {
  const view = snapshot(profile);
  const job = await chrome.runtime.sendMessage(view);
  if (approvalOnly || !job?.ticket) return;
  let sent = false;
  try {
    const row = view.rows.find(r => r.mid === job.mid && r.thread === job.thread);
    sent = await deliver(job, row);
  } finally {
    await chrome.runtime.sendMessage({ticket: job.ticket, sent});
  }
}

async function pollApproval(config) {
  const inMentions = Boolean(document.querySelector(mentionGrid));
  const {target} = await chrome.runtime.sendMessage({approval:"lookup",
    thread: inMentions ? "" : conversation()});
  if (!target || inMentions || conversation() !== target.thread) return;
  // A user may navigate the watcher tab away from Mentions to a channel.
  // Never send from the Mentions detail pane or an unrelated chat.
  if (config.watch && (target.chat ||
      !all(document, channelSelector).some(node => node.dataset.mid === target.mid))) return;
  const {rows} = snapshot(config.profile, target.mid);
  if (rows.length !== 1 || rows[0].chat !== target.chat) return;
  const row = rows[0];
  const job = await chrome.runtime.sendMessage({approval:"claim",row});
  if (!job?.approved || !job.ticket || !Number.isFinite(job.expires)) return;
  let sent = false;
  try {
    job.failure = "editor";
    sent = await deliver(job,row);
  } finally {
    await chrome.runtime.sendMessage({approval:"result",ticket:job.ticket,sent,attempted:job.attempted === true,failure:job.failure});
  }
}

async function start() {
  const config = await chrome.runtime.sendMessage({init: true}).catch(() => null);
  if (!config) {
    if (chrome.runtime.id) setTimeout(start, 4000);
    return;
  }
  const scan = config.watch ? mentionWatcher(config) : () => poll(config.profile, config.approvalOnly);
  let busy = false;
  const tick = async (scanOnly = false) => {
    if (busy || !chrome.runtime.id) return;
    busy = true;
    try {
      if (config.watch) await scan();
      if (!scanOnly && config.approvalOnly) await pollApproval(config);
      if (!config.watch) await scan();
    }
    catch { /* The next scan reconnects. Claimed deliveries are never retried. */ }
    finally { busy = false; }
  };
  if (config.watch) {
    chrome.runtime.onMessage.addListener((message, sender, respond) => {
      if (!message.scanMentions || sender.id !== chrome.runtime.id) return;
      respond({watching:true});
      tick(true);
    });
  }
  setInterval(tick, 4000);
  document.addEventListener("visibilitychange", () => tick());
  tick();
}
start();
