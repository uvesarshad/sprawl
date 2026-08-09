# Vendored renderer bundles

`graphify/exporters/webgl_html.py` inlines these files into the HTML it emits.
They are committed here rather than fetched at render time because the whole
point of that exporter is a single `.html` that opens from `file://` with **zero
network access** — no CDN, no dev server, no build step for the end user.

Both are the prebuilt UMD files straight out of the published npm tarballs. No
bundler, transpiler or post-processing was involved; they are byte-identical to
what unpkg serves.

| File | Package | Version | Global | License | SHA-256 |
|---|---|---|---|---|---|
| `sigma.min.js` | [`sigma`](https://www.npmjs.com/package/sigma) `dist/sigma.min.js` | 3.0.3 | `window.Sigma` | MIT (`LICENSE.sigma.txt`) | `58e30383ab428f832068d9d16a5215c65ba12430d438ed091c5703f398de9e16` |
| `graphology.umd.min.js` | [`graphology`](https://www.npmjs.com/package/graphology) `dist/graphology.umd.min.js` | 0.26.0 | `window.graphology` | MIT (`LICENSE.graphology.txt`) | `dc337efa23903f61e064c8e7e7f93a429e6855dccfc2458802b4ed30c621c087` |

Refresh with:

```sh
curl -sL -o graphify/exporters/vendor/sigma.min.js \
  https://unpkg.com/sigma@3.0.3/dist/sigma.min.js
curl -sL -o graphify/exporters/vendor/graphology.umd.min.js \
  https://unpkg.com/graphology@0.26.0/dist/graphology.umd.min.js
shasum -a 256 graphify/exporters/vendor/*.js
```

Then update the table above and re-run `tests/test_webgl_html.py`, which asserts
both bundles are present, contain no `</script>` sequence that could terminate
their own tag, and carry no external URL that the renderer might fetch.

Renderer choice, and the Sigma camera-ratio landmine these bundles come with, are
documented in `docs/plan/26-08-04-decide1-renderer-spike.md`.
