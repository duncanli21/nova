/* The assistant's name on the page. The server sends it (first websocket message and api/state); until then nothing here
 * shows a name. It goes in as text or as an attribute value, never as markup: it is a setting and may hold any character.
 * Elements opt in with data-name-text / data-name-aria / data-name-title, whose value is a template with {name}; their
 * markup holds the nameless wording. */
(() => {
  let name = "";
  const fill = (template, bare) => (name ? template.replace(/\{name\}/g, () => name) : bare);   // a function: "$&" in a name stays literal
  const slots = [["data-name-text", (el, v) => { el.textContent = v; }],
    ["data-name-aria", (el, v) => el.setAttribute("aria-label", v)],
    ["data-name-title", (el, v) => el.setAttribute("title", v)]];

  const isName = (value) => typeof value === "string" && value.trim() !== "";   // the one check; styles.js uses it when this file is loaded

  function set(value) {
    if (!isName(value) || value === name) return;   // no name yet, or nothing new: keep it
    name = value;
    document.title = name;
    for (const [attr, put] of slots) {
      for (const el of document.querySelectorAll("[" + attr + "]")) put(el, fill(el.getAttribute(attr), ""));
    }
    if (window.NOVA_STYLES) window.NOVA_STYLES.rename(name);   // the look is optional: the text above stands without it
  }

  // The wake word is its own setting: "" means the assistant always listens, and there is then nothing to say.
  const say = (word) => (word ? `say "${word}"` : "");

  window.NOVA_NAME = { set, get: () => name, fill, say, isName };
})();
