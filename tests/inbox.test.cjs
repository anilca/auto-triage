const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

function setup(approval = false) {
  const events = {};
  const elements = {};
  for (const id of ["draft", "copy", "investigate", "copy-suggestion", "suggestion", "rewrite", "feedback", "draft-status", ...(approval ? ["approve","edit","cancel-edit","confirmation","preview","confirm-send","cancel-send"] : [])]) {
    elements["#" + id] = {addEventListener: (key, fn) => {events[id + key] = fn;}};
  }
  const draft = elements["#draft"];
  draft.textContent = "Only the reply";
  const rewrite = elements["#rewrite"];
  elements["#investigate"].dataset = {url:"/investigate/1"};
  elements["#suggestion"].textContent = "Suggestion";
  rewrite.dataset = {url: "/rewrite/1", revision: "a"};
  rewrite.form = {querySelectorAll: () => [rewrite]};
  if (approval) {
    Object.assign(draft,{value:"Original",defaultValue:"Original",readOnly:true,focus(){}});
    Object.assign(elements["#edit"],{dataset:{url:"/draft/1",revision:"a"},form:rewrite.form});
    Object.assign(elements["#confirmation"],{showModal(){this.open=true;},close(){this.open=false;}});
  }
  const writes = [];
  const ctx = vm.createContext({
    document: {querySelector: s => elements[s], addEventListener() {}},
    navigator: {clipboard: {writeText: async t => writes.push(t)}},
    setInterval() {}, FormData: class extends Map { constructor() { super(); } },
    fetch: async () => ({ok:true, json: async () => ({draft: "New reply", revision: "b"})})
  });
  vm.runInContext(fs.readFileSync("triage/static/inbox.js","utf8"),ctx);
  return {events,draft,writes,rewrite,ctx};
}

test("copy uses only current text including edits", async () => {
  const {events,draft,writes} = setup();
  await events.copyclick();
  draft.value = "Edited";
  await events.copyclick();
  assert.deepEqual(writes, ["Only the reply","Edited"]);
});

test("regenerate updates copy and preserves displayed text on error", async () => {
  const {events,draft,writes,rewrite,ctx} = setup();
  await events.rewriteclick();
  assert.equal(rewrite.dataset.revision,"b");
  await events.copyclick();
  assert.deepEqual(writes,["New reply"]);
  ctx.fetch = async () => ({ok:false,status:502});
  await events.rewriteclick();
  assert.equal(draft.textContent,"New reply");
  assert.equal(rewrite.disabled,false);
});

test("preview and cancel do not post, final confirmation sends only the preview",async()=>{
  const {events,draft,ctx}=setup(true);
  const calls=[];
  ctx.fetch=async (url,{body})=>{
    calls.push([url,body.get("action"),body.get("draft")]);
    return {ok:true,json:async()=>({draft:"Edited",revision:"b",status:"sent"})};
  };
  ctx.location={assign:url=>assert.equal(url,"/?tab=History&id=1")};
  events.editclick();
  draft.value="Edited";
  await events.editclick();
  assert.equal(draft.readOnly,true);
  events.approveclick();
  events["cancel-sendclick"]();
  await events["confirm-sendclick"]();
  assert.deepEqual(calls,[["/draft/1","save","Edited"]]);
  events.approveclick();
  await events["confirm-sendclick"]();
  await events["confirm-sendclick"]();
  assert.deepEqual(calls[1],["/draft/1","confirm_send","Edited"]);
  assert.equal(calls.length,2);
});

test("activity refresh respects edits and ignores unchanged questions", async () => {
  const {ctx,events} = setup(true);
  let reloads = 0;
  let revision = "a";
  ctx.location = {reload: () => reloads++};
  ctx.document.body = {dataset:{questions:"a"}};
  const health = {};
  ctx.document.querySelector = s => s==="#health" ? health : null;
  ctx.fetch = async () => ({ok:true,json:async()=>({questions:revision,health:"watching"})});
  await ctx.checkActivity();
  assert.equal(health.textContent,"watching");
  assert.equal(reloads,0);
  revision="b";
  await ctx.checkActivity();
  assert.equal(reloads,1);
  events.editclick();
  await ctx.checkActivity();
  assert.equal(reloads,1);
});

test("investigation refreshes evidence without submitting or replacing the saved reply", async () => {
  const {events,draft,writes,ctx} = setup(true);
  const calls = [];
  ctx.location = {reload: () => calls.push("reload")};
  ctx.fetch = async url => { calls.push(url); return {ok:true}; };
  await events.investigateclick();
  assert.deepEqual(calls, ["/investigate/1","reload"]);
  await events["copy-suggestionclick"]();
  assert.deepEqual(writes, ["Suggestion"]);
  assert.equal(draft.value,"Original");
  events.editclick();
  await events.investigateclick();
  assert.equal(calls.length,2);
});

test("inbox search filters locally, handles empty results and restores the list", () => {
  const rows = [{textContent:"Jamie · Billing"}, {textContent:"Nadia · Design"}];
  const empty = {};
  const filter = {addEventListener(_, handler) { this.run = handler; }};
  const document = {
    querySelector: key => ({"#filter":filter, "#no-results":empty})[key],
    querySelectorAll: () => rows,
    addEventListener() {}
  };
  vm.runInNewContext(fs.readFileSync("triage/static/inbox.js","utf8"), {document, setInterval() {}});
  filter.value = "  DESIGN ";
  filter.run();
  assert.deepEqual(rows.map(row => row.hidden), [true,false]);
  filter.value = "absent";
  filter.run();
  assert.equal(empty.hidden,false);
  filter.value = "";
  filter.run();
  assert.deepEqual(rows.map(row => row.hidden), [false,false]);
  assert.equal(empty.hidden,true);
});
