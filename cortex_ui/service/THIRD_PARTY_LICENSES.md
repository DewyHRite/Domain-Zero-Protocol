# Third-Party Licenses — Cortex UI

This file lists the open-source license obligations for every package that is
**bundled into the built Cortex UI SPA** (`frontend/cortex-ui/dist/`, shipped
to consumers as `cortex_ui/service/static/`). It does NOT list build-time-only
tooling (TypeScript, Vite, Vitest, `@vitejs/plugin-react`, `@types/*`,
`fast-check`, `jsdom`) — those are `devDependencies` in `package.json` and are
never present in the built output; only what actually ships is listed here.

This is the **source of truth**, tracked in git. `scripts/distro/
build_cortex_ui_assets.py` copies this file to `cortex_ui/service/
THIRD_PARTY_LICENSES.md` — a **sibling** of `cortex_ui/service/static/`, not
a file inside it — at build time, so it ships alongside the SPA bundle in
every published distro (see "Where this file ships" below, which already
described this correctly; this opening paragraph previously did not — fixed
under SEC-CORTEXUI-9.13.0-054). `scripts/distro/check_third_party_licenses.py`
is a fail-closed release gate that verifies this file exists and lists every
runtime dependency declared in `package.json`'s `dependencies`, by exact
name + version — a version bump without a matching update here fails the
gate (see that script's own docstring).

## Direct runtime dependencies

Parsed directly from `frontend/cortex-ui/package.json` → `dependencies`
(the `check_third_party_licenses.py` gate re-derives this same list from the
same source at release time, so it cannot silently drift from what is
actually declared).

### react 19.2.8

- **License**: MIT
- **Copyright**: Copyright (c) Meta Platforms, Inc. and affiliates.
- **Source of license text**: `node_modules/react/LICENSE` (installed
  package, verified 2026-08-23 against the pinned `package.json` version)

```text
MIT License

Copyright (c) Meta Platforms, Inc. and affiliates.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### react-dom 19.2.8

- **License**: MIT
- **Copyright**: Copyright (c) Meta Platforms, Inc. and affiliates.
- **Source of license text**: `node_modules/react-dom/LICENSE` (installed
  package, verified 2026-08-23 against the pinned `package.json` version)

```text
MIT License

Copyright (c) Meta Platforms, Inc. and affiliates.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### culori 4.0.2

- **License**: MIT
- **Copyright**: Copyright (c) 2018 Dan Burzo
- **Source of license text**: `node_modules/culori/LICENSE` (installed
  package, verified 2026-08-23 against the pinned `package.json` version)

```text
MIT License

Copyright (c) 2018 Dan Burzo

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Transitive runtime dependency actually bundled

The three direct dependencies above are not the whole story: `react-dom`
declares a runtime dependency on `scheduler`, and `scheduler` **is** compiled
into the shipped bundle — confirmed 2026-08-23 by grepping the built
`dist/assets/index-*.js` chunk for scheduler's `unstable_scheduleCallback`
export, which is present. Because `package.json`'s own `dependencies` block
does not name transitive packages, `check_third_party_licenses.py`'s CHECK 2
(direct deps only) cannot see this package on its own; CHECK 3 closes that
gap by **walking the full resolved dependency graph** in
`package-lock.json` — starting from the three direct dependencies above and
following each visited package's own declared dependencies — rather than
relying on a hand-maintained list of "known" transitive packages (see
`check_third_party_licenses.py`'s `compute_transitive_runtime_deps()` and
its docstring). `scheduler` is simply the one package that walk currently
resolves; if a future dependency bump introduces another bundled transitive
runtime package, the same walk will surface it automatically, and CHECK 3
will fail until this file is updated to list it.

### scheduler 0.27.0 (transitive, via react-dom)

- **License**: MIT
- **Copyright**: Copyright (c) Meta Platforms, Inc. and affiliates.
- **Source of license text**: `node_modules/scheduler/LICENSE` (installed
  package, verified 2026-08-23 against `package-lock.json`'s resolved
  `node_modules/scheduler` entry)

```text
MIT License

Copyright (c) Meta Platforms, Inc. and affiliates.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Font: Inter (OFL)

The Inter typeface files (`Inter-*.woff2`) that ship with the Cortex UI are
licensed under the SIL Open Font License, Version 1.1. The full license text
follows.

```text
Copyright (c) 2016 The Inter Project Authors (https://github.com/rsms/inter)

This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is copied below, and is also available with a FAQ at:
http://scripts.sil.org/OFL

-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION AND CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```

## Relationship to `NOTICE.md`

This file covers **open-source license compliance for bundled third-party
code** (React, react-dom, culori, scheduler, Inter). It is a distinct
concern from the repository root's `NOTICE.md`, which is the **trademark /
franchise-affiliation disclaimer** ("Domain Zero Protocol is inspired by
Jujutsu Kaisen, not affiliated with its rights holders") — see `NOTICE.md`
for that statement, mechanically enforced by
`scripts/distro/check_notice_presence.py`. `NOTICE.md` is retained verbatim
per its own directive and is not edited by this file or its gate.

## Where this file ships

`frontend/cortex-ui/` is the maintainer-only Vite/React source tree (see
`package.json`'s own `description`) and is **not** shipped as source in the
public distro — it is excluded by omission from `scripts/distro/
publish-manifest.yaml`'s `include_folders`/`include_files` allowlists, the
same allowlist-by-omission posture already documented at that manifest's
own top-of-file comment for the rest of this directory.

What consumers actually receive is a **copy of this file**, placed by
`scripts/distro/build_cortex_ui_assets.py`'s `copy_license_file()` step
(added alongside the existing `dist/` → `static/` copy) at
`cortex_ui/service/THIRD_PARTY_LICENSES.md` — a **sibling** of
`cortex_ui/service/static/`, not a file inside it. That location is
declared explicitly in `publish-manifest.yaml`'s `include_files` (it is not
covered by the `cortex_ui/service/static` folder-level entry, which only
sweeps in files *inside* `static/`).

Placement as a sibling of `static/`, rather than inside it, follows the same
precedent `BUILD_INFO.json` established under SEC-CORTEXUI-9.13.0-049 the
same day: `cortex_ui/service/app.py`'s SPA catch-all route serves *anything*
under `static/` to *any* caller, pre-authentication, with zero filename
filtering. Unlike `BUILD_INFO.json` (which was moved out because it has no
runtime UI purpose and gratuitously discloses build provenance), this file's
content is not sensitive — open-source license notices are meant to be
publicly readable. But nothing in the running UI ever *fetches* this file at
request time either, so there is no functional reason to route it through
that pre-auth surface at all; keeping it out is simply the more conservative
default, at zero cost, consistent with the posture this codebase already
adopted hours earlier in the same file for the same reason (no route needs
it, so no route serves it). It ships to every consumer install the same way
`NOTICE.md` does — present in the installed tree as compliance evidence, not
served through the browser UI.

The new release gate, `scripts/distro/check_third_party_licenses.py`, is
**not** added to `publish-manifest.yaml` — it lives under `scripts/distro/`,
which is maintainer-only release tooling that is never shipped (the same
posture already established for `check_notice_presence.py` and every other
script in that directory; see `publish-manifest.yaml`'s own "scripts/distro/*
are MAINTAINER-INTERNAL release tooling" note). It checks *this* file (the
tracked source under `frontend/cortex-ui/`), independent of where the build
wrapper later copies it.
