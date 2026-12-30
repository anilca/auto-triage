const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

function fixture(chat, inline = false) {
  const thread = chat ? "19:a_b@unq.gbl.spaces" : "19:abc@thread.tacv2";
  const mid = String(Date.now());
  const element = props => ({getClientRects: () => [1], querySelectorAll: () => [], ...props});
  const body = element({innerText: "Can you check this?"});
  const author = element({innerText: "Colleague"});
  const messages = [body];
  const editor = element({
    innerText: "", isConnected: true,
    contains: node => node === editor,
    dispatchEvent: () => true,
    querySelector: () => null, focus: () => {document.activeElement = editor;}
  });
  const button = element({
    isConnected:true, dataset:{trackThreadId: thread},
    click() {
      messages.push(element({innerText: editor.innerText}));
      editor.innerText = "";
    }
  });
  let active = chat || inline;
  const root = element({
    dataset: {mid}, isConnected: true, matches: () => !chat,
    closest: () => root, contains: e => e === editor || e === button,
    querySelector(selector) {
      if (selector.includes("message-body")) return body;
      if (selector.includes("author-")) return author;
      if (selector.includes("sendMessageCommands")) return button;
      if (selector.includes("userid")) return {getAttribute: () => "28:test"};
      if (selector.includes("profile-card")) return {getAttribute: () => chat ? "" : " Bot Available"};
    },
    querySelectorAll(selector) {
      if (selector.includes("ckeditor")) return active ? [editor] : [];
      if (selector.includes("placeholder-reply")) return active ? [] : [element({click: () => {active = true;}})];
      if (selector.includes("sendMessageCommands")) return [button];
      if (selector.includes("message-body")) return messages;
      return [];
    }
  });
  const box = element({
    closest: () => root, contains: root.contains,
    querySelectorAll: selector => selector.includes("message-body") ? [] : root.querySelectorAll(selector)
  });
  editor.closest = () => box;
  const selection = {
    isCollapsed: true,
    collapse(node) {this.anchorNode = this.focusNode = node;}
  };
  const document = {
    getSelection: () => selection,
    querySelector: selector => selector.includes("treegrid") ? null : ({getAttribute: () => "Profile picture of Reviewer."}),
    querySelectorAll(selector) {
      if (selector.includes("entity-header")) return chat ? [] : [button];
      if (selector.includes("sendMessageCommands")) return [button];
      return [root];
    },
    execCommand(cmd, show, value) {editor.innerText = value; return true;}
  };
  class DataTransfer extends Map {
    setData(key,value) {this.set(key,value);}
  }
  class ClipboardEvent {
    constructor(type,options) {this.type=type; Object.assign(this,options);}
  }
  const ctx = vm.createContext({document, setTimeout, DataTransfer, ClipboardEvent});
  vm.runInContext(fs.readFileSync("extension/mentions.js","utf8"),ctx);
  vm.runInContext(fs.readFileSync("extension/teams.js","utf8").replace(/start\(\);\s*$/, ""),ctx);
  const row = ctx.snapshot("Reviewer").rows[0];
  return {ctx,row,editor,body,messages,button};
}

for (const chat of [true,false]) {
  test(chat ? "direct chat" : "channel thread", async () => {
    const {ctx,row,messages} = fixture(chat);
    assert.equal(ctx.snapshot("Other").rows.length,0);
    assert.equal(row.bot,!chat);
    assert.equal(row.chat,chat);
    assert.equal(await ctx.deliver({text:"Approved",alert:!chat},row),true);
    assert.equal(messages[1].innerText,"Approved");
  });
}
test("does not overwrite a draft or send after navigation",async () => {
  const {ctx,row,body,editor,messages,button} = fixture(true);
  editor.innerText="Unfinished";
  assert.equal(await ctx.deliver({text:"Approved"},row),false);
  assert.equal(editor.innerText,"Unfinished");
  editor.innerText="";
  body.innerText="Edited";
  assert.equal(await ctx.deliver({text:"Approved"},row),false);
  body.innerText=row.body;
  button.dataset.trackThreadId="another";
  assert.equal(await ctx.deliver({text:"Approved"},row),false);
  assert.equal(messages.length,1);
});

function mentionFixture() {
  const mid = Date.now()-3000, profile="Reviewer";
  const make = (id, author, body, personal=false) => {
    const content = {innerText:body, getClientRects:()=>[1], querySelector:()=>personal?{}:null};
    return {dataset:{mid:String(id)},getClientRects:()=>[1],closest:()=>null,
      querySelector:s=>s.includes("author-")?{innerText:author}:content};
  };
  const nodes=[make(mid,"Speaker","Reviewer can you check?",true),
    make(mid+200,"Other","I am looking"),make(mid+300,"Reviewer","Yes, I checked.")];
  const row={isConnected:true,id:"message-slice-card-MentionsSliceCardItem|"+(mid+1000),
    getClientRects:()=>[1],getAttribute:()=>"true",querySelector:s=>({innerText:s.includes("preview")?"Speaker: Reviewer can you check?":"Project"})};
  const document={hidden:true,querySelector:()=>({getAttribute:()=>"Profile picture of Reviewer."}),
    querySelectorAll:s=>s.includes("treegrid")?[row]:s.includes("track-thread")?[{getClientRects:()=>[1],dataset:{trackThreadId:"19:team@thread.tacv2"}}]:nodes};
  const sent=[];
  const chrome={runtime:{sendMessage:async msg=>{sent.push(msg);return {accepted:true}}}};
  const ctx=vm.createContext({document,chrome,setTimeout});
  for (const file of ["mentions","teams"]) vm.runInContext(fs.readFileSync("extension/"+file+".js","utf8").replace(/start\(\);\s*$/,""),ctx);
  return {ctx,mid,profile,nodes,row,sent,document};
}

test("personal mention uses the actual message ID and only later replies from the profile",()=>{
  const {ctx,mid,profile,nodes}=mentionFixture();
  const [card]=ctx.mentionCards(mid-1,12);
  assert.equal(ctx.mentionCards(mid+2000,12).length,0);
  const item=ctx.readMention(profile,card);
  assert.equal(item.mid,String(mid));
  assert.equal(item.personal,true);
  assert.deepEqual([...item.replies],["Yes, I checked."]);
  assert.equal(ctx.readMention("Other",card),undefined);
  nodes.push(nodes[0]);
  assert.equal(ctx.readMention(profile,card),undefined);
});

test("watcher scans visible tabs and deduplicates background reads",async()=>{
  const {ctx,mid,profile,sent,document}=mentionFixture();
  const scan=ctx.mentionWatcher({profile,since:mid-1,hours:12});
  document.hidden=false;
  await scan();
  assert.equal(sent[0].status,"reading");
  document.hidden=true;
  await scan();await scan();await scan();
  assert.equal(sent.flatMap(m=>m.rows).length,1);
  assert.ok(sent.every(m=>m.watch && !m.ticket));
});

test("worker reuses one session-scoped background tab and leaves the regular tab alone",async()=>{
  let state={}, created=0, listener, alarm, missing=false;
  const chrome={
    alarms:{create(){},onAlarm:{addListener(fn){alarm=fn;}}},
    storage:{session:{get:async()=>state,set:async value=>{state=value;}}},
    tabs:{get:async id=>{if(missing)throw Error();return {id};},create:async opts=>{assert.equal(opts.active,false);created++;return {id:42};}},
    action:{onClicked:{addListener(){}}},
    runtime:{onMessage:{addListener(fn){listener=fn;}},onInstalled:{addListener(){}},onStartup:{addListener(){}}}
  };
  const ctx=vm.createContext({chrome,importScripts(){},local:{profile:"Reviewer",since:1,hours:12}});
  vm.runInContext(fs.readFileSync("extension/worker.js","utf8"),ctx);
  const init=id=>new Promise(resolve=>listener({init:true},{frameId:0,url:"https://teams.cloud.microsoft/",tab:{id}},resolve));
  const results=await Promise.all([init(1),init(2),init(42)]);
  assert.deepEqual(results.map(r=>r.watch),[false,false,true]);
  assert.equal((await init(42)).watch,true);
  assert.equal(created,1);
  missing=true;
  assert.ok(alarm,"missing periodic watcher recovery");
  await alarm({name:"relay-mentions"});
  assert.equal(created,2);
});

test("conversation windows isolate channels and preserve quotes and speaker roles", () => {
  const {ctx} = mentionFixture();
  const messages = Array.from({length:20}, (_,i) => ({
    mid:String(100+i), scope:"panel", root:"a", author:"Speaker", body:String(i)
  }));
  const target = {...messages[17],quoted:"Original proposal"};
  messages[19].author = "Reviewer";
  const get = thread => ctx.conversationContext(messages,target,thread,"Reviewer");
  assert.equal(get("19:a@unq.gbl.spaces").earlier.length,10);
  assert.equal(get("19:a@thread.v2").earlier.length,15);
  messages[15].root = "b";
  messages[16].scope = "other";
  const channel = get("19:a@thread.tacv2");
  assert.equal(channel.earlier.length,15);
  assert.equal(channel.earlier[0],"Speaker · 0");
  assert.equal(channel.quoted,"Original proposal");
  assert.deepEqual([...channel.later],["Speaker · 18"]);
  assert.deepEqual([...channel.replies],["19"]);
  target.root = undefined;
  assert.equal(get("19:a@thread.tacv2").earlier.length,0);
});

for (const chat of [true,false]) {
  test("approved reply requires a matching original and a single claim " + chat,async()=>{
    const {ctx,row,messages}=fixture(chat);
    const calls=[];
    ctx.chrome={runtime:{sendMessage:async msg=>{
      calls.push(msg);
      if (msg.approval==="lookup") return {target:row};
      if (msg.approval==="claim") return {ticket:"test",approved:true,text:"Approved",expires:Date.now()+15000,alert:!chat};
    }}};
    await ctx.pollApproval({profile:"Other"});
    assert.equal(messages.length,1);
    const select=ctx.document.querySelector;
    ctx.document.querySelector=selector=>selector.includes("treegrid") ? {} : select(selector);
    await ctx.pollApproval({profile:"Reviewer",watch:true});
    ctx.document.querySelector=select;
    assert.equal(messages.length,1);
    await ctx.pollApproval({profile:"Reviewer"});
    assert.equal(messages[1].innerText,"Approved");
    assert.equal(calls.at(-1).sent,true);
    assert.equal(calls.filter(c=>c.approval==="claim").length,1);
  });
}

test("approved channel post with an already open inline editor on the former watcher tab", async () => {
  const {ctx,row,messages,editor}=fixture(false,true);
  const responses=[];
  ctx.chrome={runtime:{sendMessage:async msg=>{
    if(msg.approval==="lookup") return {target:row};
    if(msg.approval==="claim") return {approved:true,ticket:"fake",text:"Example",expires:Date.now()+15000,alert:true};
    responses.push(msg);
  }}};
  const config={profile:"Reviewer",watch:true};
  editor.innerText="Unsent";
  await ctx.pollApproval(config);
  assert.equal(messages.length,1);
  assert.equal(editor.innerText,"Unsent");
  assert.equal(responses[0].failure,"occupied");
  editor.innerText="";
  await ctx.pollApproval(config);
  assert.equal(messages.length,2);
  assert.equal(responses[1].sent,true);
  assert.equal(responses[1].attempted,true);
});

test("reject an inline composer belonging to a different post", async () => {
  const {ctx,row,editor,messages}=fixture(false,true);
  editor.closest=()=>({closest:()=>({})});
  assert.equal(await ctx.deliver({approved:true,alert:true,expires:Date.now()+10000,text:"Example"},row),false);
  assert.equal(messages.length,1);
});

test("wait for a delayed CKEditor paste without inserting twice", async () => {
  const {ctx,row,editor,messages}=fixture(false,true);
  ctx.document.execCommand=()=>assert.fail("paste already consumed");
  editor.dispatchEvent=event=>{
    assert.equal(event.type,"paste");
    assert.equal(ctx.document.getSelection().anchorNode,editor);
    setTimeout(()=>{editor.innerText=event.clipboardData.get("text/plain");},220);
    return false;
  };
  const job={approved:true,alert:true,expires:Date.now()+10000,text:"Confirmed"};
  assert.equal(await ctx.deliver(job,row),true);
  assert.deepEqual(messages.slice(1).map(m=>m.innerText),["Confirmed"]);
});

test("do not click Send if the editor rolls back a successful insertion", async () => {
  const {ctx,row,editor,messages}=fixture(false,true);
  ctx.document.execCommand=()=>{
    editor.innerText="Confirmed";
    setTimeout(()=>{editor.innerText="";},30);
    return true;
  };
  const job={approved:true,alert:true,expires:Date.now()+10000,text:"Confirmed"};
  assert.equal(await ctx.deliver(job,row),false);
  assert.equal(job.failure,"insert");
  assert.equal(job.attempted,undefined);
  assert.equal(messages.length,1);
});

test("do not repeat an existing reply in the channel thread", async () => {
  const {ctx,row,messages,editor}=fixture(false,true);
  messages.push({...messages[0],innerText:"Confirmed"});
  const job={approved:true,alert:true,expires:Date.now()+10000,text:"Confirmed"};
  assert.equal(await ctx.deliver(job,row),false);
  assert.equal(job.attempted,undefined);
  assert.equal(editor.innerText,"");
  assert.equal(messages.length,2);
});

test("watchdog wakes only the Teams reader and leaves unrelated sites alone", async () => {
  let alarm, tab = {id:12, status:"complete", url:"https://teams.cloud.microsoft/"};
  const calls = [];
  const chrome = {
    storage:{session:{get:async()=>({watchId:12})}},
    tabs:{
      get:async()=>tab,
      sendMessage:async(id,message)=>{calls.push([id,message.scanMentions]);return {watching:true};},
      reload:async id=>calls.push(["reload",id])
    },
    alarms:{onAlarm:{addListener(fn){alarm=fn;}}},
    runtime:{onMessage:{addListener(){}},onInstalled:{addListener(){}},onStartup:{addListener(){}}},
    action:{onClicked:{addListener(){}}}
  };
  const ctx=vm.createContext({chrome,importScripts(){},local:{profile:"Reviewer",since:0,hours:12}});
  vm.runInContext(fs.readFileSync("extension/worker.js","utf8"),ctx);
  const wake=()=>alarm({name:"relay-mentions"});
  await wake();
  tab.discarded=true;
  await wake();
  tab.url="https://example.org/";
  await wake();
  assert.deepEqual(calls,[[12,true],["reload",12]]);
});

test("periodic wake reads a mention without approval polling or a visible timer",async()=>{
  const {ctx,document,profile,mid,sent}=mentionFixture();
  document.hidden=false;
  document.addEventListener=()=>{};
  ctx.setInterval=()=>{};
  let listener;
  ctx.chrome.runtime={
    id:"reader",onMessage:{addListener(fn){listener=fn;}},
    sendMessage:async msg=>{
      if(msg.init) return {profile,watch:true,approvalOnly:true,since:mid-1,hours:12};
      sent.push(msg);
      return {accepted:true};
    }
  };
  await ctx.start();
  await new Promise(resolve=>setImmediate(resolve));
  sent.length=0;
  listener({scanMentions:true},{id:"reader"},response=>assert.ok(response.watching));
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(sent.length,1);
  assert.equal(sent[0].rows[0].mid,String(mid));
  assert.equal(sent[0].watch,true);
});
