import type { MessageDetail } from "../api/types";

export function escapeHtml(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

const formatting = new Set(
  "a b blockquote br caption code col colgroup dd del div dl dt em h1 h2 h3 h4 h5 h6 hr i li ol p pre s small span strong sub sup table tbody td tfoot th thead tr u ul".split(" "),
);

function webUrl(value: string | null) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

// Templates are inert while parsing. Rebuild only readable elements, never
// copying sender CSS, attributes, embedded documents or active content.
export function messageBody(detail: MessageDetail, images = false) {
  if (!detail.html_body) {
    return { html: `<pre>${escapeHtml(detail.text_body ?? "")}</pre>`, hasImages: false };
  }
  const input = document.createElement("template");
  input.innerHTML = detail.html_body;
  const output = document.createElement("template");
  const doc = output.content.ownerDocument;
  let hasImages = false;

  function copy(source: Node, target: Node) {
    for (const child of source.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) {
        target.appendChild(doc.createTextNode(child.textContent ?? ""));
        continue;
      }
      if (!(child instanceof HTMLElement)) continue;
      const tag = child.localName;
      if (["style", "script", "iframe", "object", "noscript", "template", "title"].includes(tag)) continue;
      if (tag === "img") {
        const src = webUrl(child.getAttribute("src"));
        const alt = child.getAttribute("alt") ?? "";
        if (src) hasImages = true;
        if (src && images) {
          const image = doc.createElement("img");
          image.referrerPolicy = "no-referrer";
          image.alt = alt;
          image.src = src;
          target.appendChild(image);
        } else if (alt) {
          target.appendChild(doc.createTextNode(alt));
        }
        continue;
      }
      if (!formatting.has(tag)) {
        copy(child, target);
        continue;
      }
      const element = doc.createElement(tag);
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
  copy(input.content, output.content);
  return { html: output.innerHTML, hasImages };
}

export function readingDocument(body: string, images: boolean, plainText: boolean) {
  return `<!doctype html><html><head>
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'; style-src 'unsafe-inline'; img-src ${images ? "https: http:" : "'none'"}">
    <meta name="referrer" content="no-referrer">
    <style>
      :root { color-scheme: light; background: #fff; color: #192338 }
      a { color: #4842ba }
      @media (prefers-color-scheme: dark) {
        :root { color-scheme: dark; background: #181e2a; color: #eef1f8 }
        a { color: #bfbaff }
      }
      body { margin: 12px; font: 14px system-ui,sans-serif; overflow-wrap: anywhere }
      pre { white-space: pre-wrap }
      .plain-text pre { margin: 0; max-width: 80ch; font: inherit; line-height: 1.65 }
      img { max-width: 100%; height: auto }
    </style></head><body class="${plainText ? "plain-text" : ""}">${body}</body></html>`;
}
