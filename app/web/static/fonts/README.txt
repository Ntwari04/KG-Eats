Fonts served by the app itself, so visitors' browsers never contact Google.

Bricolage Grotesque (headings) and Inter (text), both variable fonts under the SIL Open Font License 1.1
(https://openfontlicense.org). Bricolage Grotesque is by Mathieu Triay; Inter is by Rasmus Andersson.
The files are Google Fonts' own woff2 subsets, downloaded on 2026-12-16 from fonts.gstatic.com:

  bricolage-grotesque-latin.woff2      bricolagegrotesque/v10/...OJWiawA1Xp.woff2      weights 600 and 700
  bricolage-grotesque-latin-ext.woff2  bricolagegrotesque/v10/...OJWiawDVXplDs.woff2    extra accented letters
  inter-latin.woff2                    inter/v21/UcC73FwrK3iLTeHuS_nVMrMxCp50SjIa1ZL7.woff2   weights 400 to 700
  inter-latin-ext.woff2                inter/v21/UcC73FwrK3iLTeHuS_nVMrMxCp50SjIa25L7SUc.woff2 extra accented letters

"latin" covers English, French and Kinyarwanda. "latin-ext" is fetched by the browser only when a page uses a
letter outside latin. The rules that describe them are the @font-face blocks in ../style.css.

The server tells browsers to keep .woff2 files for 30 days (app/web/routes.py). The names carry no version, so if
a font is ever replaced, give the new file a new name, or visitors keep the old one for up to 30 days.
