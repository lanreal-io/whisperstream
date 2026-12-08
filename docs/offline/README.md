# Bundled documentation

Edit the source-edition articles in [articles](articles). The registry in
[articles.ts](toolchain/src/articles.ts) supplies ordering, headings and links;
the exporter adds the model-recovery chapter. There is one article source per
chapter and no marketing-site fallback.

The standalone [toolchain](toolchain/package.json) renders the PDF and searchable
Markdown into `frontend/src/assets/documentation`. Its renderer, guide styles,
print styles, embedded fonts and locked dependencies are included here. No website
server, deployment configuration or network-loaded assets are needed to render.

From the repository root:

```powershell
npm --prefix docs/offline/toolchain ci
npm --prefix docs/offline/toolchain run docs:offline
npm --prefix docs/offline/toolchain run docs:check
npm --prefix docs/offline/toolchain run docs:check -- --base origin/main
node scripts/check-offline-docs.mjs
```

PDF generation uses installed Microsoft Edge by default. Set
`PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` for another installed Chromium executable.
The check commands validate inputs, local chapter links, Markdown output and
the complete output inventory against the generated manifest; they do not need
to launch a browser. Frontend prebuild runs the dependency-free inventory guard.

Commit changed inputs and generated outputs together. For an app release, the
article edits and their bundle go in the release's site PR, and the app PR
carries a byte-identical copy of the generated bundle, so `main` can briefly
have a bundle newer than its articles; `check-offline-docs.mjs` therefore
checks only the bundle against its manifest, and `docs:check --base <commit>`
requires freshness only for the inputs changed since that commit. To change the
toolchain or fonts during that window, regenerate with the site PR's articles
checked out temporarily, then restore the older articles. Inspect the PDF after
content or style changes, and preserve [font licensing](fonts/OFL.txt). Changes
to user-visible help must match the selected app release and its legal terms.

The deployment chapter includes the optional Windows `DisableHistory` policy for
new installations. It documents `/DISABLEHISTORY=1`, direct 64-bit HKLM deployment,
restart and validation steps, and independent removal without deleting old data.
