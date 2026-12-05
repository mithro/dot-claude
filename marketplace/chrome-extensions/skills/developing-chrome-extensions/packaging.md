# Stable IDs, builds and distribution

Read this before adding a signing key, a build script, a version scheme or an
install method. It comes from one project that built a signed CRX and a Debian
package (`chrome-rewrite-bitly`) and one that needed a fixed ID for OAuth
(`chrome-youtube-better`). Read their `scripts/build.py` before writing a new
one.

## The extension ID

| How it is loaded | ID comes from |
|---|---|
| Unpacked, no `key` in the manifest | SHA-256 of the folder's absolute path |
| Unpacked with `"key"` in the manifest, or a signed CRX | SHA-256 of the public key (DER, SubjectPublicKeyInfo) |

Either way: the first 32 hex digits, with `0-9a-f` written as `a-p`.

```python
def extension_id(data: bytes) -> str:          # the path's bytes, or the DER public key
    digest = hashlib.sha256(data).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)
```

Decide early whether the ID must be stable. It must when anything outside the
extension names it: an OAuth client (`chrome.identity`), a native messaging
host's `allowed_origins`, an enterprise policy, another extension. Then:

- generate a key once (`openssl genrsa 2048`), keep the private half out of
  the repository, and put the base64 DER public key in the manifest as `key`
  for development builds;
- commit the expected ID (an `EXTENSION_ID` file) and make the build fail if
  the key in use gives a different one. `crx3` silently creates a new key when
  the key file is missing, which would ship a different extension.

## Building

- Build from a staged copy, not the source folder: leave out `_*` (Chrome
  reserves the prefix and writes `_metadata/` into loaded folders), tests and
  local configuration. Test that no archive member starts with `_`.
- A manifest with per-machine values (an OAuth client ID, a `key`) is rendered
  from a template into `build/`; that folder is what gets loaded.
- Private values (real addresses, tokens) live in a git-ignored local file,
  and committed tests use placeholders.
- **Versions must sort.** Chrome and dpkg both compare numerically by part.
  If development builds are `X.Y.Z.<run>` and releases `X.Y.Z`, a release
  sorts below its own development build. Give every build, tagged ones too,
  `X.Y.Z.<run number>`.
- `crx3` (npm) signs and writes `updates.xml`:
  `npx --no-install crx3 -p KEY -o out.crx -x updates.xml --appVersion V --crxURL URL -- STAGE_DIR`.

## CI for builds

- The signing key is a repository secret, written to a file with `printf`,
  and removed in a step with `if: always()`. Until the secret exists the build
  job fails; that is expected.
- Build an unsigned zip on every push, and the CRX only when the secret is
  present, so forks and pull requests still get a result.
- Tests run before the build and need no secret
  ([automated-tests.md](automated-tests.md)).
- Secret scanning cannot be turned on for a private repository without
  Advanced Security (the API answers 422).

## Installing on machines you manage

Google Chrome on Linux installs a non-store extension only through policy.
The design below was built and unit-tested, but **never confirmed in a
browser**: treat it as a starting point and verify it first, in a throwaway
Chrome with a policy directory of its own, before telling anyone it works.

- A JSON file in `/etc/opt/chrome/policies/managed/` (Chromium:
  `/etc/chromium/policies/managed/`) with
  `"ExtensionInstallForcelist": ["<ID>;file:///usr/share/<pkg>/updates.xml"]`
  and an `ExtensionSettings` entry with `"override_update_url": true`; the
  manifest's `update_url` is the same `file://` URL. Chrome's policy page says
  the update URL may be `http`, `https` or `file`.
- A fallback that was never tried:
  `/usr/share/google-chrome/extensions/<ID>.json` with `external_crx`.

For the Debian package around it:

- Do not list the policy files in `DEBIAN/conffiles`. Conffiles survive
  `dpkg -r`, which would leave Chrome force-installing an extension whose
  `updates.xml` is gone.
- Normalise modes to 0755/0644 and build with
  `dpkg-deb --root-owner-group`; otherwise the package carries your umask and
  user.
- The package name fixes the install path and therefore the `update_url`.
  Renaming the package later strands installed copies.

## Before calling it shipped

- The path the user will actually install by has been exercised end to end
  somewhere that is not the user's browser.
- Anything that was not exercised is listed as such in the README, not
  described in the present tense.
- Claims about what the extension prevents are no wider than what was tested
  (a redirect rule does not stop the address bar's DNS prefetch).
