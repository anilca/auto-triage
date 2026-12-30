const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

test("only supported efforts are shown, keeping the prior choice when possible", () => {
  let change;
  const dataset = {efforts: "medium,high,max", default: "medium"};
  const model = {selectedOptions: [{dataset}], addEventListener: (_, fn) => {change = fn;}};
  const effort = {value: "high", replaceChildren(...options) {
    this.options = options;
    this.value = options.find(o => o.selected).value;
  }};
  vm.runInNewContext(fs.readFileSync("triage/static/settings.js", "utf8"), {
    document: {querySelector: id => id === "#model" ? model : effort},
    Option: function(label, value, initial, selected) {Object.assign(this, {label, value, selected});}
  });
  change();
  assert.equal(effort.value, "high");
  dataset.efforts = "medium,xhigh";
  change();
  assert.equal(effort.value, "medium");
  assert.deepEqual(effort.options.map(o => o.label), ["Medium", "Extra high"]);
});
