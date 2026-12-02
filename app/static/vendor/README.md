# Vendored files

Served from `/static/vendor/` so the dashboard loads nothing from a CDN (CSP `script-src 'self'`).

| File | Source | Integrity |
|---|---|---|
| `htmx-2.0.11.min.js` | npm `htmx.org@2.0.11`, `dist/htmx.min.js` | tarball `sha512-Thx/WtpeOQqSrqBCw/A1cwGJGg4UrVa3+sW0GmrM3p4gJgO89ecH4qtbnyzDDWFvBTqjnIMCgELTNt636dtamA==` (matches the npm registry); file sha256 `d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717` |

License: Zero-Clause BSD (`htmx-LICENSE.txt`).

To update: download the tarball from the npm registry, check its `dist.integrity`, replace the file, rename it with the new version, and update the `<script>` tag in `app/templates/base.html` and this table.
