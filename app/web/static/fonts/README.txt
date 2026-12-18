Fonts served by the app itself, so visitors' browsers never contact Google.

Plus Jakarta Sans (headings and text), a variable font (weights 200 to 800) under the SIL Open Font License 1.1
(https://openfontlicense.org), designed by Tokotype. The files are Google Fonts' own woff2 subsets, downloaded on
2026-12-18 from fonts.gstatic.com:

  plus-jakarta-sans-latin.woff2      plusjakartasans/v12/LDIoaomQNQcsA88c7O9yZ4KMCoOg4Ko20yw.woff2      weights 400 to 800
  plus-jakarta-sans-latin-ext.woff2  plusjakartasans/v12/LDIoaomQNQcsA88c7O9yZ4KMCoOg4Ko40yyygA.woff2   extra accented letters

"latin" covers English, French and Kinyarwanda. "latin-ext" is fetched by the browser only when a page uses a
letter outside latin. The rules that describe them are the @font-face blocks in ../style.css.

The server tells browsers to keep .woff2 files for 30 days (app/web/routes.py). The names carry no version, so if
a font is ever replaced, give the new file a new name, or visitors keep the old one for up to 30 days.

Replaced on 2026-12-18: Bricolage Grotesque and Inter (the orange design) gave way to Plus Jakarta Sans with the
indigo and lime design (see docs/design-system.md).
