import type { MessageDetail } from "../api/types";

export function escapeHtml(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

const formatting = new Set(
  "a b blockquote br caption code col colgroup dd del div dl dt em h1 h2 h3 h4 h5 h6 hr i li ol p pre s small span strong sub sup table tbody td tfoot th thead tr u ul".split(" "),
);

const presentation = new Set(
  "class id dir lang align valign width height cellpadding cellspacing colspan rowspan bgcolor border face size color nowrap".split(" "),
);

// CSSOM expands shorthands like background and border. Keep only properties
// that cannot fetch resources, even when the reader allows remote <img> tags.
const properties = new Set(`
  background-color color display visibility opacity box-sizing box-shadow
  width min-width max-width height min-height max-height float clear
  border-collapse border-spacing table-layout vertical-align
  font-family font-size font-weight font-style line-height letter-spacing
  text-align text-indent text-transform text-decoration-line text-decoration-color
  white-space word-break overflow-wrap overflow-x overflow-y
  list-style-type list-style-position direction
`.trim().split(/\s+/));
for (const side of ["top", "bottom", "left", "right"]) {
  properties.add(`padding-${side}`);
  properties.add(`margin-${side}`);
  for (const part of ["width", "style", "color"]) properties.add(`border-${side}-${part}`);
}
for (const corner of ["top-left", "top-right", "bottom-left", "bottom-right"]) {
  properties.add(`border-${corner}-radius`);
}

function copyStyles(source: CSSStyleDeclaration, target: CSSStyleDeclaration) {
  for (const name of source) {
    if (properties.has(name)) {
      target.setProperty(name, source.getPropertyValue(name), source.getPropertyPriority(name));
    }
  }
}

function readerRules(rules: CSSRuleList): string {
  const result = [];
  for (const rule of rules) {
    if (rule instanceof CSSStyleRule) {
      const style = document.createElement("span").style;
      copyStyles(rule.style, style);
      if (style.length) result.push(`${rule.selectorText}{${style.cssText}}`);
    } else if (rule instanceof CSSMediaRule) {
      result.push(`@media ${rule.conditionText}{${readerRules(rule.cssRules)}}`);
    }
  }
  return result.join("\n");
}

function copyPresentation(source: HTMLElement, target: HTMLElement) {
  for (const attr of source.attributes) {
    if (presentation.has(attr.name)) target.setAttribute(attr.name, attr.value);
  }
  if (source.hasAttribute("style")) copyStyles(source.style, target.style);
}

function webUrl(value: string | null) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

// Only the sandboxed reading pane gets sender formatting. Quotes also enter
// the compose editor, so keep the default representation free of sender CSS.
export function messageBody(detail: MessageDetail, reader?: { images: boolean }) {
  if (!detail.html_body) {
    return { html: `<pre>${escapeHtml(detail.text_body ?? "")}</pre>`, hasImages: false };
  }
  // Parse in an inert template document so even the original images cannot
  // load. An html context preserves the sender's head and body attributes.
  const doc = document.createElement("template").content.ownerDocument;
  const input = doc.createElement("html");
  input.innerHTML = detail.html_body;
  const output = doc.createElement("body");
  let hasImages = false;

  function copy(source: Node, target: Node) {
    for (const child of source.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) {
        target.appendChild(doc.createTextNode(child.textContent ?? ""));
        continue;
      }
      if (!(child instanceof HTMLElement)) continue;
      const tag = child.localName;
      if (tag === "style") {
        if (reader && typeof CSSStyleSheet.prototype.replaceSync === "function") {
          const sheet = new CSSStyleSheet();
          sheet.replaceSync(child.textContent ?? "");
          const style = doc.createElement("style");
          // Style text is serialized as raw HTML before srcDoc reparses it.
          style.textContent = readerRules(sheet.cssRules).replace(/</g, "\\3c ");
          if (child.hasAttribute("media")) style.media = child.getAttribute("media")!;
          target.appendChild(style);
        }
        continue;
      }
      if (["script", "iframe", "object", "noscript", "template", "title"].includes(tag)) continue;
      if (tag === "img") {
        const src = webUrl(child.getAttribute("src"));
        const alt = child.getAttribute("alt") ?? "";
        if (src) hasImages = true;
        if (src && reader?.images) {
          const image = doc.createElement("img");
          copyPresentation(child, image);
          image.referrerPolicy = "no-referrer";
          image.alt = alt;
          image.src = src;
          target.appendChild(image);
        } else if (alt) {
          target.appendChild(doc.createTextNode(alt));
        }
        continue;
      }
      if (!formatting.has(tag) && !(reader && ["center", "font", "section", "header", "footer", "button"].includes(tag))) {
        copy(child, target);
        continue;
      }
      const element = doc.createElement(tag);
      if (reader) copyPresentation(child, element);
      if (tag === "a") {
        const href = webUrl(child.getAttribute("href"));
        if (href) {
          element.setAttribute("href", href);
          element.setAttribute("target", "_blank");
          element.setAttribute("rel", "noopener noreferrer");
        }
      }
      target.appendChild(element);
      copy(child, element);
    }
  }
  for (const section of input.children) {
    if (reader && section instanceof HTMLBodyElement) copyPresentation(section, output);
    copy(section, output);
  }
  return { html: reader ? output.outerHTML : output.innerHTML, hasImages };
}

export function readingDocument(body: string, images: boolean, plainText: boolean) {
  return `<!doctype html><html><head>
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'; style-src 'unsafe-inline'; img-src ${images ? "https: http:" : "'none'"}">
    <meta name="referrer" content="no-referrer">
    <style>
      :root { color-scheme: light; background: #fff; color: #192338 }
      a { color: #4842ba }
      ${plainText ? `@media (prefers-color-scheme: dark) {
        :root { color-scheme: dark; background: #181e2a; color: #eef1f8 }
        a { color: #bfbaff }
      }` : ""}
      body { margin: 12px; font: 14px system-ui,sans-serif; overflow-wrap: anywhere }
      pre { white-space: pre-wrap }
      .plain-text pre { margin: 0; max-width: 80ch; font: inherit; line-height: 1.65 }
      img { max-width: 100% }
    </style></head>${plainText ? `<body class="plain-text">${body}</body>` : body}</html>`;
}
