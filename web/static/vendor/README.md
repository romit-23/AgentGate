# Vendored third-party files

Served as-is from `/static/vendor/` (the CSP allows only `'self'`, so nothing comes from a CDN).

| File | Version | Source | Licence |
|---|---|---|---|
| `gsap.min.js` | 3.15.1 | npm `gsap` (`dist/gsap.min.js`) | GSAP Standard "no charge" licence |
| `ScrollTrigger.min.js` | 3.15.1 | npm `gsap` (`dist/ScrollTrigger.min.js`) | GSAP Standard "no charge" licence |

**GSAP's licence is not the MIT licence.** GSAP is free to use, including commercially, under
GreenSock's Standard "no charge" licence: <https://gsap.com/standard-license>. The files keep
their own licence header and are not relicensed with this repository. The rest of AgentGate is
MIT.

Fonts are in `../fonts/`, under the SIL Open Font License 1.1 (`Inter-OFL.txt`,
`JetBrainsMono-OFL.txt`), from the npm packages `@fontsource-variable/inter` 5.3.0
(`inter-latin-wght-normal.woff2`) and `@fontsource/jetbrains-mono` 5.3.0 (latin 400 and 500).

To update GSAP: `npm pack gsap`, copy the two `dist/*.min.js` files, bump the table.
