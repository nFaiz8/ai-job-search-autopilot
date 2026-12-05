# Template: jake-1page

- **Type:** CV
- **Source extension:** .tex
- **Engine/toolchain:** pdflatex
- **Page limit:** 1 page(s)
- **Fonts:** Computer Modern via T1/cm-super (distribution fonts - TinyTeX needs `tlmgr install cm-super`)
- **Class/packages:** article + latexsym, fullpage (preprint), titlesec, marvosym, color, verbatim, enumitem, hyperref, fancyhdr, babel, tabularx, fontenc, textcomp

## Compile command

    cd <output dir> && rm -f <file>.pdf && mkdir -p build && pdflatex -interaction=nonstopmode -halt-on-error -output-directory=build <file>.tex && mv build/<file>.pdf ./

(TinyTeX binaries live in `$HOME/Library/TinyTeX/bin/universal-darwin` - prepend to PATH.)

## Style rules

- US letter, single column, exactly 1 page. Jake Gutierrez resume layout (MIT).
- Section order: Education, Experience, Projects, Student Organizations (optional; cut first when space is tight), Skills.
- Header: name, phone | email | city/state. No LinkedIn and no GitHub unless you decide otherwise.
- Education: describe it exactly as it is (for example "Transfer Track to <University>; B.S. Electrical Engineering, <University>; Expected Graduation: <Month Year>"). Never imply an admission, enrollment or degree you do not have. No GPA by default.
- Bullets use \resumeItem{...} with \textbf{} on the key metric/technology; dates use `--`.
- Use the posting's own terms where truthful; reorder bullets/skills for relevance rather than adding content.
- Name only the CAD/EDA tool actually used for each board (for example KiCad); other tools may appear in Skills only, never attributed to a board you did not design in them.

## Known pitfalls

- Missing cm-super produces bitmap Type3 fonts (blurry, poor ATS parsing). Verify with `pdffonts` that all fonts are Type 1.
- `\resumeSubheading` columns overflow (Overfull \hbox) if the italic left text is too long - shorten it rather than shrinking fonts.
- `%`, `&`, `$`, `#`, `_` must be escaped in content.
