# Page rules shared fixture

What a brand page (`.html`), logo (`.svg`) or stylesheet (`.css`, `.scss`) may contain before a consumer writes or
serves it. `bin/brand-fetch.mjs` (`PAGE_RULES`, `pageProblems`) is the reference; the Python port (axis
`bin/brand-fetch.py`, vendored into rc-files and tensor-infrastructure) must behave the same. Every copy loads this
folder in its tests: its rules literal must equal `rules.json`, and every case in `cases.json` must give exactly the
recorded result. Copy this folder as it is; do not regenerate it in a consumer.

| Path | What it is |
| --- | --- |
| `rules.json` | The allowlist, equal to `PAGE_RULES` |
| `cases.json` | `{"cases": [{name, path, body \| body_hex \| body_file, expect: "accept" \| "reject", problems?}]}` |
| `accept/` | A snapshot of the package's generated pages and logo SVGs, all accept cases |

A case runs `pageProblems(path, bytes)`: `body` is UTF-8 text, `body_hex` raw bytes, `body_file` a path relative to
this folder. `accept` means no problems; `reject` means exactly the list in `problems`.

In pivotal-website, `scripts/page-rules-cases.mjs` writes all three from the reference and the built dist (add a
case there, then `npm run build && node scripts/page-rules-cases.mjs`).

## Rules

An allowlist, not a blocklist. The file type follows the extension of the path.

- **Strict tokens.** The text must be UTF-8 with no ESC character (U+001B) anywhere. A page may start with `<!DOCTYPE html>` and an SVG with one of
  `svg.xmlDeclarations`; nothing else beginning `<!` or `<?` is allowed anywhere (comments, CDATA, processing
  instructions, other declarations). A start tag is `<name`, then attributes, each one whitespace then
  `name="value"` (double quotes only; no unquoted, single-quoted or valueless attribute), then `>` or `/>`. An end tag
  is `</name>`. A `<` that starts none of these fails.
- **Names.** Tag and attribute names, compared case-insensitively, must be in `html` or `svg` `tags` and
  `attributes`. These are exactly the names the package's own dist pages and logo SVGs use; a new one is a deliberate
  edit here and in `PAGE_RULES`. A tag that repeats an attribute name (case-insensitively) fails: browsers keep the
  first and most parsers the last. `http-equiv` on any tag fails (no `<meta http-equiv>` at all).
- **References.** Every `&` in text or an attribute value must start `&name;` with a name in `entities`, `&#digits;`
  or `&#xhex;` (not 0, a surrogate or past U+10FFFF). Values are decoded before they are checked.
- **Raw text.** `<style>` and `<title>` run to their own end tag; any `<` before it fails, and so does writing them
  self-closing (`<style/>`: a browser ignores the slash and reads raw text to the end tag). Their text is decoded like
  any other (an SVG's style, and a page's inline `<svg><style>`, which is foreign content, are decoded by the parser;
  decoding a page's own `<style>` only makes the check stricter).
- **Values.** After decoding, tabs, newlines and control characters are removed and the value trimmed.
  - `xmlns` and `xmlns:xlink` must equal their `namespaces` value.
  - `charset` must be `utf-8` (any case).
  - Inline CSS (`style`, attribute or element, and any other attribute whose value contains `url(`, such as an SVG
    `fill`) must contain nothing in the CSS deny list below, and its only `url()` targets, read as in a stylesheet,
    are fragments: `#` then a letter or `_`, then letters, digits, `_` or `-`. Anything else is `contains "url("`.
  - An attribute in `urlAttributes`, or any value that starts with a scheme (`letters:`) or `//` (reading `\` as
    `/`), must be an allowed target: empty (this document), `#fragment`, a path starting with exactly one `/`, or
    `https://` to a host in `supportHosts` with no userinfo or port.
- **CSS deny list**, shared by inline CSS and stylesheets, matched on the text lower-cased with control characters
  removed, in this order: `@import`, `expression(`, `image-set(`, `-webkit-image-set(`, `src(` (they load from a plain
  string), `\` (an escape could spell any of them) and `<` (it could close a `<style>` the CSS is inlined into).
  Inline CSS reports the first problem (a refused `url(` first); a stylesheet reports each as `<path> contains "<text>"`.
- **Stylesheets** (`.css`, `.scss`) may use `url()` for local targets only. Each `url(` (any case) is read as CSS
  tokenizes it, with control characters removed: after optional whitespace, a quoted target runs to its matching
  quote and must be followed by optional whitespace and `)`; an unquoted one runs to `)` (trailing whitespace dropped)
  and may not contain a quote, `(` or whitespace. A newline in a quoted target, or no terminator, is undecidable:
  `<path> has a url() that cannot be read`. A target containing `:` or `//` fails: `<path> loads <target> with
  url()`.

Messages are exact. Each port prints them as the fetch failure, which sends the run to the committed fallback.
