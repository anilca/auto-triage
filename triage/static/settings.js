const model = document.querySelector("#model");
const effort = document.querySelector("#effort");

model?.addEventListener("change", () => {
  const {efforts, default: fallback} = model.selectedOptions[0].dataset;
  const levels = efforts.split(",");
  const selected = levels.includes(effort.value) ? effort.value : fallback;
  effort.replaceChildren(...levels.map(level => {
    const label = level === "xhigh" ? "Extra high" : level[0].toUpperCase() + level.slice(1);
    return new Option(label, level, false, level === selected);
  }));
});
