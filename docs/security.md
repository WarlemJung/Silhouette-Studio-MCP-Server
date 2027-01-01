# Dependency security and temporary exception

## Runtime requirements

Python 3.11+ and Pillow 13.0+ are required. A clean Python 3.12 installation
audited on 2027-01-01 resolved Pillow 13.0.0. Testing Pillow 12.3.0 instead
reported 43 advisories, including advisories fixed in 13.0.0. There is no
published fix version for the remaining advisory in the audit output.

## CVE-2026-137940 — temporary risk treatment

The pip-audit advisory describes an integer division/modulo crash in
Pillow ImageMath using signed mode-I pixels (for example, from a crafted TIFF).
The production code does not decode user-supplied images or use ImageMath:
the only Pillow integration creates a new RGB canvas, draws vector primitives
and encodes the result as PNG. SVG imports parse vector paths, not raster
image contents. The architecture test verifies the allowed Pillow import and
call boundary and runs in CI.

The CI dependency audit temporarily excludes only CVE-2026-137940, through
2027-01-31 UTC. This is an exposure-based risk treatment, **not a library patch
or a claim of zero vulnerabilities**. All other advisories and audit errors
remain blocking. Starting 2027-02-01 UTC the full audit is blocking again.
Remove the exception as soon as a fixed Pillow release is available, upgrade
and rerun all verification. If an image decoding or ImageMath feature is added,
remove the exception first and reassess the exposure.

The project package is excluded from the PyPI scan because it is a local
distribution; all installed dependencies (including quality tools) are
enumerated at their resolved versions. Dependabot tracks dependency and
GitHub Actions updates.
