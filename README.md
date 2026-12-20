<div align="center">

# DeepSeek Harnix

Nix packaging and declarative configuration for [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) (dsh).

English | [中文](README.zh.md)

[![CI](https://github.com/WangYiBen0/deepseek-harnix/actions/workflows/ci.yml/badge.svg)](https://github.com/WangYiBen0/deepseek-harnix/actions/workflows/ci.yml)
[![Update dsh versions](https://github.com/WangYiBen0/deepseek-harnix/actions/workflows/update-versions.yml/badge.svg)](https://github.com/WangYiBen0/deepseek-harnix/actions/workflows/update-versions.yml)
[![Built with Nix](https://img.shields.io/badge/Built_With-Nix-5277C3.svg?logo=nixos&labelColor=73C3D5)](https://nixos.org)
[![platforms](https://img.shields.io/badge/platforms-x86__64--linux_%7C_aarch64--linux_%7C_aarch64--darwin-informational)](#platforms)
[![powered by dsh](https://img.shields.io/badge/powered_by-dsh-4D6BFE?style=flat-square&logo=deepseek&logoColor=white)](https://github.com/deepseek-ai/deepseek-harness)

**every packaged dsh release** becomes a package set, **out-of-tree plugins**
build from npm or any source tree, and **profiles** are managed declaratively.

</div>

- **every packaged dsh release** becomes a package set under
  `legacyPackages.<system>.dshPackageSets`, with
  `latest` / `latestRc` / `latestStable` / … channel shortcuts; its
  `deepseek-harness` is overridable with
  `.override { pluginList = [ … ]; }`,
- **`git`** builds the pinned head of upstream's default branch
  (`pkgs/git.json`), so there is always a set newer than the last
  release,
- **`mkDshPlugin`** builds an out-of-tree plugin ("bundle") from an npm
  package or any source tree — no manual metadata; **`mkDshPlugins`** builds
  a whole set from one declarations file (npm `latest`, GitHub-tracked or
  vendored sources), with versions and hashes frozen in a generated lock,
- **`pkgs/plugins.index.json`** is a vendored snapshot of the generated
  Discover format-1 index of every genuine DSH plugin under the GitHub topic
  `dsh-plugins`, published by the separate catalog repository
  [`WangYiBen0/dsh-plugin-index`](https://github.com/WangYiBen0/dsh-plugin-index);
  each entry's npm name comes from its package's `package.json` `name`, never
  a repository slug. The default catalog builds from it, exposes every entry
  under `legacyPackages.<system>.dshPlugins.<scope>.<package>` (or
  `unscoped.<package>`), and a GitHub Action syncs the snapshot and its lock,
- **`pkgs/versions.json`** is an append-only hash list; a GitHub Action appends
  new upstream `dsh-v*` releases automatically,
- **NixOS / Home Manager modules** manage dsh profiles and their plugin lists
  declaratively, and can run the web UI as a systemd user service.

## Quick start

```console
# Run the latest packaged release
$ nix run .#dsh

# A channel's newest — these are real packages, so `nix flake show` lists them
$ nix build .#deepseek-harness-rc
$ nix build .#deepseek-harness-git      # upstream's default branch head

# Build a specific release. Nothing is pre-instantiated: the package is
# generated from the version string when it is named, so `packages` never
# grows with the release list.
$ nix build .#legacyPackages.x86_64-linux.dshPackageSets."0.2.1-rc.2".deepseek-harness

# From Nix code, skip the attrset and call the generator directly
$ nix eval --impure --raw --expr '((builtins.getFlake (toString ./.))
    .legacyPackages.x86_64-linux.dshPackage "0.2.1-rc.2").drvPath'

# List packaged releases and channels. `nix flake show` cannot help here: it
# prints derivations, and an attribute set of attribute sets is not one.
$ nix eval .#legacyPackages.x86_64-linux.dshPackageSets --apply builtins.attrNames
[ "0.1.0-rc.7" "0.1.0-rc.8" … "0.2.1-rc.2" "0.2.1-rc.3"
  "latest" "latestAlpha" "latestRc" "git" ]
```

## Platforms

| `systems` entry | Status |
| --- | --- |
| `x86_64-linux` | CI builds the end-to-end plugin check, the Home Manager module check and the package tests |
| `aarch64-linux` | CI builds the same checks on a native ARM runner; the NixOS VM test is not run there (hosted ARM runners have no KVM) |
| `aarch64-darwin` | evaluated in CI on every push (`nix flake check --all-systems`); same package definition, same plugin builder, but nothing is built or run — there is no macOS runner |

Intel Macs are not listed: current nixpkgs dropped `x86_64-darwin`, so evaluating that system aborts
before any of this flake's code runs.

Three platform branches exist; only the first two are Linux-only:

- the runtime wrapper adds `bubblewrap` to `PATH` on Linux only (macOS has
  no namespace sandbox; the wrapper simply ships without it),
- `programs.dsh.services.web` is a systemd user unit, so it is a no-op on
  Darwin,
- the NixOS VM test and the registry-tarball check (which reads a tarball's
  metadata through import-from-derivation) exist only where they can run.

Everything else — the package, profiles, plugin building and the CLI — is
platform-independent.

`dshPackageSets` keys are the exact version strings plus channel shortcuts:
`latest` (newest overall), `git` (the pinned branch head) and
`latest<Channel>` — `latestStable`, `latestRc`, `latestBeta`, `latestAlpha`
— each present only when that channel has a release. Channels are derived
from the semver pre-release label.

Flake outputs:

| Output | Contents |
| --- | --- |
| `packages.<system>.deepseek-harness` | newest release candidate (`latestRc`, also `default`) — dsh has no stable release yet; see the `TODO(release)` in `lib/default.nix`. No per-release packages, so the list never grows with the release count |
| `packages.<system>.deepseek-harness-<channel>` | `-stable`, `-rc`, `-beta`, `-alpha`: one alias per channel that has a release, same derivation as its version |
| `packages.<system>.deepseek-harness-git` | the pinned head of upstream's default branch (`pkgs/git.json`) |
| `apps.<system>.*` | `dsh` — run the CLI without installing; `update-plugin-lock` — regenerate a plugin lock (see [Baking in plugins](#baking-in-plugins)) |
| `packages.<system>.dsh-plugin-registry` | static npm registry tree built from the default plugin catalog |
| `legacyPackages.<system>.dshPackageSet` | function `version -> package set` (Nix code only; instantiates one release on demand) |
| `legacyPackages.<system>.dshPackage` | function `version -> deepseek-harness` derivation (Nix code only) |
| `legacyPackages.<system>.dshPackageSets.<version>` | package set per release, keyed by the exact version string (each entry is a thunk) |
| `legacyPackages.<system>.dshPackageSets.latest`, `.latestRc`, …, `.git` | channel shortcuts (newest per pre-release label, plus the branch head) |
| `legacyPackages.<system>.dshPlugins` | default plugin catalog: hand-maintained fixtures plus the vendored external topic index snapshot, pinned by `pkgs/plugins.lock.json`, nested by npm name — `dshPlugins.<scope>.<package>` for scoped names and `dshPlugins.unscoped.<package>` for unscoped names |
| `lib.mkDshPluginFor.<system>`, `lib.mkDshPluginsFor.<system>` | plugin builder / plugin-set builder for a named system (pure); `lib.mkDshPlugin` / `lib.mkDshPlugins` are the impure forms |
| `overlays.default` | `deepseek-harness`, `mkDshPlugin`, `mkDshPlugins` and `dshPackageSets` (version-keyed only — no `latest`/`git` shortcuts) into a pkgs |
| `nixosModules.default`, `homeModules.default` | declarative profiles and services |
| `checks.<system>.*` | up to thirteen checks (Linux adds the VM and module checks; the registry-tarball check is x86_64-linux only); `plugin-e2e`, `dsh-modules-vm` and `home-manager-module` are the load-bearing ones (see Development) |

Each package set exposes `deepseek-harness` (alias `dsh`), `withPlugins`,
`mkDshPlugin`, `mkDshPlugins`, and `version`.

Only names from the flake schema are used at the top level (`packages`,
`apps`, `checks`, `lib`, `legacyPackages`, `overlays`, `nixosModules`,
`homeModules`): a bespoke output such as `dshPackageSets` makes `nix flake
check` print `warning: unknown flake output …` and `nix flake show` render
it as `unknown`, so the non-derivation data lives under `legacyPackages`
instead. The Home Manager entry point is `homeModules`, which upstream Nix
lists as a known output in its flake schema (`src/nix/flake.cc`) —
`homeManagerModules` was the wrong name. Lix 2.9x still predates that entry
and warns `unknown flake output 'homeModules'`; the warning is harmless, the
output works. Note that `nix flake show` renders every function-valued output
(`lib`, `homeModules`, `overlays`) as `unknown` on both implementations.

## Baking in plugins

dsh loads plugins ("bundles") from two anchors: the running installation
first, then the active profile's `node_modules`. `pluginList` symlinks plugin
packages into the installation, so **every profile** can use them without a
package-manager run and without network access:

```nix
# Build a plugin for a named system. A flake output cannot use
# `builtins.currentSystem` (evaluation is pure), so the system is explicit;
# inside NixOS/Home Manager just use `pkgs.mkDshPlugin` from the overlay.
let
  flake = builtins.getFlake "github:WangYiBen0/deepseek-harnix";
  system = "x86_64-linux";
  mkDshPlugin = flake.lib.mkDshPluginFor.${system};
in
(flake.legacyPackages.${system}.dshPackageSets.latest.deepseek-harness).override {
  pluginList = [
    (mkDshPlugin {
      source = fetchFromGitHub {
        owner = "acme";
        repo = "dsh-plugin-acme";
        tag = "v1.2.3";
        hash = "sha256-…";
      };
      # First build: leave `pnpmDepsHash = lib.fakeHash;` — the error prints
      # the real "got:" hash to copy in.
      pnpmDepsHash = "sha256-…";
    })
  ];
}
```

Baked-in means **resolvable**, not active: activation is per-profile state
(see the module section, or activate interactively with `dsh plugin` / the web
UI's plugin manager).

### The DRY way: declarations, a lock, one command

Writing versions and hashes by hand does not scale past one plugin. Declare
**what** you want and let a lock file record **what that resolved to** — no
hash is ever written by a human:

```nix
# my-plugins.nix — three declaration forms:
{
  acme = {
    npmName = "@acme/dsh-plugin-acme";
    npmVersion = "latest";          # the lock freezes the concrete version
    # optional: npmName defaults to "dsh-${key}" for registry declarations

  };
  whale = {
    github = "acme/dsh-plugin-whale";   # or { owner, repo, branch }: the
  };                                    # branch head, frozen by the lock
  tui = {
    github = "acme/dsh-tui";
    nestedPnpmDir = "vendor/dsh-std";   # the build's nested workspace; the
  };                                    # lock pins its store as nestedPnpmDepsHash
  local-thing.source = ./local-thing;   # a tree you own; ship it a lockfile
}
```

Resolve or refresh the lock — npm versions, GitHub branch heads, tree hashes
and dependency-store hashes; afterwards every build is fully offline:

```console
$ nix run github:WangYiBen0/deepseek-harnix#update-plugin-lock -- \
    --declarations ./my-plugins.nix --lock ./plugins.lock.json
```

Regeneration is cheap when little moved: the lock records a fingerprint of
each tracked plugin's lockfile bytes and of the fetchers' tool versions, and
while it matches, recorded dependency-store hashes are reused without any
build — a branch head that moved without touching dependencies re-pins in
seconds. `--jobs N` (default 4) runs the probes that *are* needed side by
side, `--only a,b` limits a run to named plugins, and
`--refetch-dep-hashes` ignores the fingerprints and re-derives everything.
`--source-only` pins only the Git trees and records their manifest snapshots
(the first, fast pass for a topic-sized catalog); each entry whose
dependency-store hash is not resolved yet carries `depsPending`, which is
evaluation-safe and is filled by a later dependency pass. `--max-seconds`
stops scheduling new probes after a budget and checkpoints the partial lock,
and `--transport curl` downloads archives without going through the Nix
daemon.

And turn the whole set into a `pluginList`:

```nix
let
  flake = builtins.getFlake "github:WangYiBen0/deepseek-harnix";
  system = "x86_64-linux";
  plugins = flake.lib.mkDshPluginsFor.${system} {
    declarations = ./my-plugins.nix;
    pluginLock = ./plugins.lock.json;
  };
in
(flake.legacyPackages.${system}.dshPackageSets.latest.deepseek-harness).override {
  pluginList = builtins.attrValues plugins;
}
```

Inside NixOS/Home Manager the overlay shortens this to
`pkgs.mkDshPlugins { declarations = ./my-plugins.nix; pluginLock = ./plugins.lock.json; }`.
Re-runs are idempotent; `--check` (add `--online` to also re-resolve moving
refs) fails when the lock no longer matches the declarations. This
repository's own catalog is maintained the same way, with one extra generated
input: `pkgs/plugins.index.json` comes from the GitHub topic scan, the
hand-maintained fixtures stay in `pkgs/dsh-plugin-declarations.nix`, and the
catalog workflow regenerates `pkgs/plugins.lock.json` on every run.

### `mkDshPlugin`

```nix
mkDshPlugin {
  # One of (exactly one; `source` is the source-tree form):
  source = fetchFromGitHub { … };       # any source tree / fetcher result
  npmName = "@acme/dsh-plugin-acme";    # or fetch from the npm registry, with
  npmVersion = "1.2.3";                 #   a version — or "latest", resolved
  hash = "sha256-…";                    #   by `pluginLock` — and the tarball hash

  # The DRY form: no version, no hashes, one generated file.
  pluginLock = ./plugins.lock.json;     # `scripts/lock-dsh-plugins.py` writes it
  lockKey = "@acme/dsh-plugin-acme";    # defaults to `npmName`

  # Optional:
  packageDir = "packages/plugin";       # workspace member (monorepos)
  pname = "…";                          # override metadata detected from
  version = "…";                        #   package.json
  pnpmDepsHash = lib.fakeHash;          # deps store hash (pnpm projects)
  npmDepsHash = lib.fakeHash;           # … or yarnDepsHash (yarn)
  npmLockfile = ./package-lock.json;    # lock for a tarball shipping none
  npmBuildScript = "build";             # also used as pnpmBuildScript
  npmBuild = false;                     # rebuild a tarball that ships lib/
  npmRegistry = null;                   # registry override for the build
  autoInstallPeers = null;              # null = follow the lockfile
  npmFlags = null;                      # extra `npm ci` flags
  dshVersionRange = ">=0.2.1-alpha.1 <0.3";  # static compatibility gate
  nestedPnpmDeps = fetchPnpmDeps { … }; # pnpm store for a nested workspace
  nestedPnpmDir = "vendor/dsh-std";     # … and where to point it
  pruneDevDependencies = false;         # drop devDependencies from output
  env = { … };                          # extra build env
  nativeBuildInputs = [ … ];
  meta = { … };
}
```

With `pluginLock`, `npmVersion = "latest"` means "the version the lock froze":
the call site keeps tracking the tag while `plugins.lock.json` holds the
concrete version, the tarball hash, the dependency-store hash and (for a
tarball that ships no lockfile) the resolved `package-lock.json`. An argument
still wins over the lock, so a one-off pin needs no lock edit.

Behavior:

- for a GitHub tree the generator records the package name/version/description
  and the npm platform constraints in the lock, so evaluating the catalog needs
  no import-from-derivation; direct source and tarball picks still read
  `package.json` with one tiny cached read,
- the lockfile selects the package manager (pnpm / npm / yarn), built fully
  offline; a plugin that declares dependencies but has no lockfile fails at
  build time with instructions unless `pluginLock` (a generated entry) or
  `npmLockfile` supplies one,
- the output is the plugin package directory (`package.json` at `$out`)
  together with its `node_modules` — a self-contained package, the same shape
  dsh's profile loader expects for out-of-tree bundles. For an npm/yarn
  workspace member the build script runs in `packageDir` and dependencies
  hoisted into the workspace root are merged into `$out/node_modules` (the
  pnpm path uses `pnpm deploy --prod` instead),
- a pnpm workspace that also builds a **nested** workspace with its own
  lockfile (`vendor/…`, a git submodule) needs its own dependency store:
  `nestedPnpmDeps` is unpacked and `nestedPnpmDir`'s `pnpm-workspace.yaml` is
  extended with `storeDir` + `offline` (pnpm 11 ignores `.npmrc` and
  `npm_config_*` for these settings). In the declarative form only
  `nestedPnpmDir` is written — the generator probes that store and the lock
  pins it as `nestedPnpmDepsHash`, which `dsh-plugins.nix` turns back into
  the fetcher on the same submodule-complete tree,
- `npmBuildScript` selects the script for both package managers; plugins that
  run a verification harness from `build` (dsh-tui) can point it at `compile`,
- peers (cordis and friends) are **not** auto-installed (`autoInstallPeers =
  false`): dsh's runtime resolver supplies the installation's single shared
  instance to every profile plugin, so a plugin must never bundle a second
  cordis.

Accessible as `lib.mkDshPluginFor.<system>`, as `pkgs.mkDshPlugin` through
`overlays.default`, or per package set:
`legacyPackages.<system>.dshPackageSets.latest.mkDshPlugin`. The unprefixed
`lib.mkDshPlugin` only works in an impure evaluation (it reads
`builtins.currentSystem`); in a pure flake evaluation it throws rather than
guessing a system.

### `mkDshPlugins`

The set form wraps `mkDshPlugin`: it takes the two DRY arguments
(`declarations`, `pluginLock`) plus any `mkDshPlugin` argument, which becomes
the default for every entry in the set. The declaration map is keyed by plugin
name; each value is one of the three forms above. A `github` entry resolves
through `pkgs.fetchFromGitHub` from the lock's frozen `rev`/`hash` —
evaluating without a lock entry (or with a stale one) throws with the
regenerate command. When a GitHub-tracked plugin declares dependencies but
ships no lockfile, the lock generator resolves one with npm and records it
next to the lock (same result as passing `npmLockfile` by hand); if that
resolution fails, the entry is recorded under `skipped` and the next
regeneration retries it instead of breaking the rest of the catalog.

Accessible as `lib.mkDshPluginsFor.<system>`, as `pkgs.mkDshPlugins` through
`overlays.default`, per package set
(`legacyPackages.<system>.dshPackageSets.<v>.mkDshPlugins`), and as the
impure `lib.mkDshPlugins` (same `currentSystem` restriction as
`mkDshPlugin`).

## Declarative profiles (NixOS / Home Manager)

The modules materialize dsh profiles as store-built templates synced into
`<DSH_HOME>/profiles/<name>` as real, writable directories (the manifest with
its bundle list and plugin dependencies, the user patch layer, and dsh's pnpm
settings). dsh rewrites the profile's root include file on every boot, so a
read-only symlink would not do. Plugin packages are symlinked into the
profile's `node_modules` from the store — dsh treats such out-of-tree links
as linked roots — so **no package manager and no network is ever involved**
at startup.

```nix
# Home Manager — two lines to a working web profile
{ inputs, ... }:
{
  imports = [ inputs.deepseek-harnix.homeModules.default ];

  programs.dsh = {
    enable = true;
    profiles.web.template = "web";   # the shipped web template, bundles included
    services.web.enable = true;      # build a `dsh-web` systemd user unit
  };
}
```

That is the whole configuration: `package` defaults to this flake's own build
(the one with shell completions), and `dshHome` defaults to `~/.dsh`.

A closer look, when you want plugins and a patch layer:

```nix
{ inputs, pkgs, ... }:
{
  imports = [ inputs.deepseek-harnix.homeModules.default ];

  programs.dsh = {
    enable = true;

    profiles.work = {
      # Or name a shipped template (`web`, `acp`, `headless`, `sdk`,
      # `sdk-minimal`) and skip `bundles` entirely — a template defines the
      # full list, so combining the two is rejected.
      bundles = [ "@deepseek-ai/dsh-web-app" ];

      # Plugins to install AND activate, in bundle order.
      plugins = [
        (pkgs.mkDshPlugin { source = ./my-plugin; })
      ];
      # Plugins to install but leave disabled (declarative equivalent of a
      # disabled plugin row).
      disabledPlugins = [ ];

      # Two ways to own `cordis.patch.yml`, because dsh rewrites it at
      # runtime:
      #
      #   `patches`     — configuration. Written by every activation and by
      #                   every reset, so imperative edits do not survive.
      #   `seedPatches` — starting content. Written only while the file does
      #                   not exist; a reset then leaves the live file alone.
      #                   Use this when the web UI's model picker manages it.
      seedPatches = [
        { id = "hmr"; disabled = true; }
      ];
    };

    services.web = {
      enable = true;
      profile = "work";
      host = "127.0.0.1";   # one concrete local address; wildcards rejected
      port = 3080;
    };
  };
}
```

NixOS works the same (`nixosModules.default`) plus a `programs.dsh.users`
list naming the users whose harness home receives the profiles (synced by a
system activation script, chowned to the user).

Notes:

- `profiles.<name>.template` takes a shipped template's bundle list verbatim
  (`web`, `acp`, `headless`, `sdk`, `sdk-minimal`); without one, a profile
  starts with `@deepseek-ai/dsh-base` (set
  `profiles.<name>.includeBase = false` to control the list entirely) followed
  by `bundles`. Shipped lists for reference: web =
  `@deepseek-ai/dsh-web-app`, acp = `@deepseek-ai/dsh-acp-app`, headless =
  `@deepseek-ai/dsh-headless`, sdk = `@deepseek-ai/dsh-sdk-app`,
- `seedPatches` versus `patches`: dsh's web UI, model picker and `dsh plugin`
  rewrite `cordis.patch.yml` at runtime, so a profile whose patch layer is
  live state uses `seedPatches` (declared once, then owned by dsh) rather than
  `patches` (the declaration, re-applied on every reset). Both activation and
  `dsh-config-reset` respect this: a seeded file is only ever created, never
  overwritten while it exists.

### Activation creates; `dsh-config-reset` re-syncs

Two kinds of state share `$DSH_HOME/profiles/<name>`: the declaration (bundle
list, plugins, patch layer) which Nix owns, and the runtime state
(`cordis.yml`, sessions, market data) which dsh owns and rewrites while
running. Activation and reset are therefore separate operations:

| | profile missing | profile exists |
|---|---|---|
| `nixos-rebuild switch` / `home-manager switch` | created from the store template | **left completely alone**; if the declaration changed, it prints a hint |
| `dsh-config-reset [name…]` | created | declaration overwritten from the store template; runtime state such as `cordis.yml` survives, and a `seedPatches` file is left as dsh wrote it |

So a rebuild never discards a live profile, and the way to push a changed
plugin set or patch layer onto an existing profile is explicit:

```bash
dsh-config-reset            # every declarative profile
dsh-config-reset web        # just this one
```

A directory the module did not create (no `.dsh-managed` marker) is never
touched by activation, and is adopted only when you name it in a reset. With
several `programs.dsh.users` on NixOS, each gets `dsh-config-reset-<user>`
rather than a command that would guess.

## Plugin catalog and registry subscription

The default catalog has two sources. `pkgs/plugins.index.json` is a vendored
snapshot of the generated Discover format-1 index of every genuine DSH bundle
under GitHub topic `dsh-plugins`, published by the separate catalog repository
[`WangYiBen0/dsh-plugin-index`](https://github.com/WangYiBen0/dsh-plugin-index);
`pkgs/dsh-plugin-declarations.nix` holds the hand-maintained fixtures and local
additions. In particular, an entry's npm name comes from the accepted
package's own `package.json` `name` — never from the repository slug, owner,
or directory name. `pkgs/dsh-plugin-index-declarations.nix` turns the index
into pinned Git declarations, `pkgs/dsh-plugin-catalog.nix` merges both, and
`scripts/lock-dsh-plugins.py` freezes every entry into
`pkgs/plugins.lock.json`. The flake exposes the result as `dshPlugins` nested
by npm scope/package under `legacyPackages.<system>`:
`dshPlugins.<scope>.<package>` for scoped names and
`dshPlugins.unscoped.<package>` for unscoped names, with no flattened slug or
hash suffix. It also builds `dsh-plugin-registry` — a **static npm registry
tree** that dsh's plugin manager can install from (dsh registries are npm
registries, per its `--registry` handling):

```console
$ nix build .#legacyPackages.x86_64-linux.dshPlugins.unscoped.test-persona
$ nix build .#dsh-plugin-registry
$ cd result && python3 -m http.server 4873
# then set http://127.0.0.1:4873 as the registry in dsh's plugin manager,
# or: pnpm --registry http://127.0.0.1:4873 add <plugin>
```

Each package gets an npm metadata document (`index.json` with
`dist.tarball`/`shasum`/`integrity`) and a tarball; `catalog.json`
summarizes the list. `registryBaseUrl` is overridable:
`dsh-plugin-registry.override { registryBaseUrl = "https://plugins.example.com"; }`.

### The generated topic index

Generation and Discover format-1 validation live in the separate
[`WangYiBen0/dsh-plugin-index`](https://github.com/WangYiBen0/dsh-plugin-index)
repository. There, `scripts/gen-plugin-index.py` scans the topic, follows
workspace declarations and monorepo package directories, and emits only
repositories whose default branch contains a genuine bundle: a non-private
`package.json` with a valid npm name and exact SemVer version, a non-empty
`dsh.bundle.patch` path or list, and patch files that exist inside the package
and contain more than comments. Topic-tagged non-plugins, private workspace
shells, invalid `engines.dsh` ranges, duplicate npm names and repositories
with SHA-256 commit ids (Discover format 1 requires a 40-hex commit) are
filtered out. Each surviving entry is pinned to the exact commit whose
manifests and patch files were validated, and its npm `name` is read from the
accepted package's own `package.json` `name` — never derived from the
repository slug, owner, or package directory. The same repository's standalone
`scripts/check-plugin-index.py` validates the result before it is published.

The flake vendors that published `plugins.index.json` as
`pkgs/plugins.index.json`; the update workflow
(`.github/workflows/update-plugins.yml`) fetches the latest validated snapshot,
runs the source lock pass and the budgeted dependency pass, and opens a pull
request. Auto-merge is deferred until CI has passed. There is no in-repo
scanner or format-1 validator — only the vendored snapshot and the declaration
adapter.

The catalog is split so a plugin is declared once and pinned once:

| File | Holds | Written by |
| --- | --- | --- |
| `pkgs/plugins.index.json` | vendored snapshot of the Discover format-1 topic index: npm names, exact versions, pinned Git commits, package paths and `engines.dsh` | `WangYiBen0/dsh-plugin-index` (synced by action) |
| `pkgs/dsh-plugin-index-declarations.nix` | adapter from that index to pinned `github` declarations | you |
| `pkgs/dsh-plugin-declarations.nix` | *what* a hand-maintained plugin is: `npmName`, the tag it tracks (`"latest"`), its source tree, `dshVersionRange` | you |
| `pkgs/dsh-plugin-catalog.nix` | the merged declaration table (fixtures + generated index) | you |
| `pkgs/plugins.lock.json` | *which bytes*: resolved version, tarball/tree hash, manifest snapshot, dependency-store hash, resolved `package-lock.json`, `depsPending` and `skipped` entries | `scripts/lock-dsh-plugins.py` |

```console
# Refresh the snapshot from WangYiBen0/dsh-plugin-index, then pin the catalog:
$ curl -fsSL https://raw.githubusercontent.com/WangYiBen0/dsh-plugin-index/main/plugins.index.json \
    -o pkgs/plugins.index.json
$ ./scripts/lock-dsh-plugins.py           # regenerate after any catalog change
$ ./scripts/lock-dsh-plugins.py --check   # structural drift; no network
$ ./scripts/lock-dsh-plugins.py --check --online   # also refetch moving refs
```

A declaration therefore carries no hash and, for a registry plugin, no
version either. Bumping a plugin is one declaration change plus one
regeneration; the `plugin-lock` check fails when a declaration has no lock
entry, when the lock carries a key the declarations no longer have, or when an
entry is missing a version — and `--check --online` is what compares a
recorded tarball hash against npm, because the Nix check itself cannot refetch
one.

A genuine plugin can still be impossible to package offline (a dependency tree
npm cannot resolve, a transient fetch failure, a repository that has not
published a usable lockfile). The generator records that under `skipped`
instead of aborting the whole catalog; `dsh-plugins.nix` leaves those entries
out of the buildable set, and the next run retries them. A skipped marker must
still name a real declaration and cannot overlap a pinned entry — the
`plugin-lock` check enforces both.

The catalog workflow therefore locks in two passes: `--source-only` pins every
new or moved tree (rev, hash and manifest) first, then the dependency pass
fills store hashes under a time budget. An entry left in the `depsPending` state
still evaluates and is part of `dshPlugins` under
`legacyPackages.<system>.dshPlugins.<scope>.<package>` (or
`unscoped.<package>`); only building it before its hash
is filled fails — with Nix's `got:` hash when the tree already ships a
lockfile, or with the missing-lockfile instructions when the dependency pass
has not generated one yet. The next run reuses completed entries and continues
where the budget stopped.

### Static version ranges

Catalog entries and any `mkDshPlugin` call can carry static harness
requirements. A declaration may set `dshVersionRange`, and requirements are
also derived from the plugin's own package manifest: an explicit `engines.dsh`
decides alone (peers are ignored); otherwise every `@deepseek-ai/dsh` or
`@deepseek-ai/dsh-*` range in `peerDependencies` contributes a requirement
(the three workspace peer spellings `workspace:^`, `workspace:~` and
`workspace:*` always match, mirroring dsh's runtime admission). Every
requirement — all derived peer ranges plus any declared range — must admit the
harness version. For example a plugin whose peer ranges cover only the `0.2.x`
line does not admit `0.3.0-rc.4`, so evaluation rejects it before a build
starts.

The flake enforces the gate **at evaluation time**, wherever a plugin meets a
harness version:

- `dshPackageSets.<v>.withPlugins [ … ]` fails when any requirement does not
  admit that set's version,
- `.deepseek-harness.override { pluginList = …; }` fails too — the package
  itself checks its `pluginList`, so bypassing `withPlugins` does not bypass
  the gate,
- the NixOS module asserts, and the profile derivation fails on, a profile
  plugin that has a requirement not admitting `programs.dsh.package`. (Home
  Manager has no `assertions` option, so there the profile derivation is the
  gate.)

Supported syntax: whitespace-separated `>= > <= < =` comparators, `^`,
`~`/`~>`, `||` alternatives, `x`/`X`/`*` wildcards and partial versions
(`0.2`, `0.1.x`), and `a - b` hyphen ranges, with node-semver's
`includePrerelease: true` admission semantics; pre-release versions compare
per SemVer, and `*` admits them. Empty, malformed or unsupported ranges are
unmet (fail closed), matching `semver.satisfies`. Example:
`dshVersionRange = ">=0.2.1-alpha.1 <0.3";`.

## Shell completions

dsh ships no completion support (commander has none either), so the package
installs scripts into the standard paths —
`share/bash-completion/completions/dsh`, `share/zsh/site-functions/_dsh`,
`share/fish/vendor_completions.d/dsh.fish`. They complete the launcher flags,
profile names (read from `$DSH_HOME/profiles` at runtime, merged with the
shipped template names), and `--from-default-profile` templates.

`dsh plugin` is not reimplemented: it forwards its arguments to pnpm, so the
scripts forward them to pnpm's own `completion-server` too. pnpm's command
list, its per-command option lists (including `--save-dev` for `add`) and its
workspace-aware completions therefore follow the pnpm actually installed with
dsh, instead of a list frozen into a shell script. The dsh-owned parts —
`--profile`, `-h`, and the `allow-version` / `revoke-version` /
`version-exemptions` verbs that dsh handles itself — are completed
alongside them.

With the package in `environment.systemPackages` / `home.packages`,
bash-completion, zsh, and fish pick them up automatically.

## Web UI as a systemd user service

`programs.dsh.services.web.enable` installs a `dsh-web` systemd **user**
service running `dsh --profile <profile> --no-open` (default profile `web`):

```nix
# NixOS — the unit is gated to the configured users with ConditionUser.
programs.dsh = {
  enable = true;
  users = [ "alice" ];
  services.web.enable = true;
  services.web.profile = "work";       # a managed or shipped profile
  services.web.extraArgs = [ "--verbose" ];
};

# Boot-time start without login:
users.users.alice.linger = true;
```

```nix
# Home Manager — the unit belongs to the invoking user.
programs.dsh.services.web.enable = true;
```

Manage it with `systemctl --user {start,stop,status} dsh-web`; logs via
`journalctl --user -u dsh-web`.

## Release tracking (hash list)

`pkgs/versions.json` holds one entry per packaged release:

```json
{ "version": "0.2.1-rc.2", "rev": "dsh-v0.2.1-rc.2",
  "srcHash": "sha256-…", "pnpmDepsHash": "sha256-…" }
```

[`.github/workflows/update-versions.yml`](.github/workflows/update-versions.yml)
runs daily: it lists upstream `dsh-v*` tags, and for each version missing
from the list computes the source and pnpm-dependency hashes with
[`scripts/prefetch-dsh-version.sh`](scripts/prefetch-dsh-version.sh) (the
standard two-pass fake-hash trick, against this flake's pinned nixpkgs), then
opens a pull request that appends the entries, and enables auto-merge so it
lands once CI passes (`main` requires a pull request and its checks, so there
is no direct-push path). The default
`packages.*.deepseek-harness` is always the **last** entry.

The list covers **every** historical upstream tag, so old releases stay
buildable and addressable — e.g.
`nix build .#legacyPackages.x86_64-linux.dshPackageSets."0.1.5-rc.3".deepseek-harness`. Note that the
packaging (`pkgs/deepseek-harness.nix`) is maintained against current dsh:
the further back a tag is, the likelier its build needs packaging work, even
though its hashes resolve fine.

To add a release manually:

```console
$ ./scripts/prefetch-dsh-version.sh 0.2.1-rc.2 > new.jsonl
$ python3 scripts/merge-versions.py pkgs/versions.json new.jsonl
```

The same workflow also keeps `pkgs/git.json` up to date. That file is a
single *moving* pin, not a list:

```json
{ "branch": "master", "version": "0.2.1-rc.3",
  "commit": "22ddee3…", "srcHash": "sha256-…", "pnpmDepsHash": "sha256-…" }
```

It names the head of upstream's default branch (`master`, not `main`), and
`dshPackageSets.git` builds exactly that commit — so the set is newer
than the last release without being a floating target. Refresh it by hand
with:

```console
$ ./scripts/prefetch-dsh-version.sh --git > git.json
$ python3 scripts/merge-git.py pkgs/git.json git.json
```

Its `version` stays upstream's own string (the branch head usually still
carries the last release's version), so `dsh --version` and the packaged
version test remain truthful; the derivation name gets an
`-git-<shortrev>` suffix to keep the two builds apart.

## Development

Inputs are pinned to a `github:owner/repo` ref plus the `narHash`/`rev`
recorded in flake.lock — never to a moving `archive/*.tar.gz` URL, whose hash
changes upstream and breaks every evaluation. Bump with `nix flake update`.

This is a git-tracked flake, so its inputs are the files Git *tracks*. An
uncommitted change to a tracked file **is** picked up — into a `-dirty` copy,
which Nix tells you about (`warning: Git tree … is dirty`) — while an
**untracked** file is not copied in at all. That asymmetry matters in both
directions: a dirty tree silently changes what you are building, and a new
file that was never `git add`ed silently does not exist for Nix. `git add`
before building, and release from a clean commit.

```console
$ nix build .#checks.x86_64-linux.plugin-e2e   # end-to-end: dsh + Nix-built
                                               # plugin + declarative profile
$ nix flake check --all-systems                # every check on the native
                                               # system; evaluate all the rest
```

Checks worth knowing:

| Check | What it proves |
| --- | --- |
| `plugin-e2e` | a Nix-built plugin, baked in with `pluginList`, mounts through a declarative profile and its patch layer applies in a real `dsh` |
| `dsh-modules-vm` | a real NixOS VM: `$HOME` expansion, a seeded patch layer surviving a rebuild, `dsh-config-reset` semantics, and an actual agent turn against a fake model endpoint |
| `home-manager-module` | the generated activation script and systemd unit |
| `mkDshPlugin-npm`, `mkDshPlugin-npm-workspace`, `mkDshPlugin-pnpm-workspace`, `mkDshPlugin-npm-registry` | the four packaging paths (npm lockfile, npm workspace member, pnpm workspace member, registry tarball) |
| `plugin-index` | the vendored external index snapshot parses as format 1 and maps into the declaration table |
| `plugin-lock` | `pluginLock` resolves `npmVersion = "latest"`, the repo lock covers every declaration (minus `skipped`), skipped markers name real declarations, and an unpinned plugin is an evaluation error |
| `range-eval` | `dshVersionRange` arithmetic, and that an incompatible plugin is rejected |
| `plugin-registry`, `git-pin`, `versions-json` | the registry tree, the moving `git` pin, and the release list |

`test/minimal-plugin/` is the patch-only bundle fixture used by the end-to-end
check: it builds through `mkDshPlugin`, is baked into the harness with
`pluginList`, mounts through a declaratively materialized profile, and the
check verifies its patch layer takes effect in the running dsh.

## Plugin pinning and dependency locks

A plugin is pinned at the call site, and hashes are never typed by hand. Which
shape to use depends on how much you want to own:

| What | Pinned by |
| --- | --- |
| everything, in one generated file | `pluginLock = ./plugins.lock.json` + `npmVersion = "latest"` — see [`scripts/lock-dsh-plugins.py`](scripts/lock-dsh-plugins.py) |
| the artifact | `hash` of the registry tarball (`npmName` + `npmVersion`) or of the source tree (`source`) |
| the dependency tree | the lockfile **you** own: `npmLockfile = ./package-lock.json`, or a `source` tree whose `pnpm-lock.yaml` covers the plugin plus `pnpmDepsHash` |
| the ABI | `dshVersionRange`, checked against the harness version at evaluation time |

The lock path is the DRY one, and it is what this repository's own catalog
uses: the declaration names the package and the tag, the generator resolves
the version, the tarball hash, the dependency-store hash and — when the
published tarball or a GitHub tree declares dependencies but ships no
lockfile — a `package-lock.json` next to the lock. A GitHub entry also records
the resolved manifest snapshot, so evaluating the catalog on a foreign system
does not need import-from-derivation. One regeneration per bump, no digest
copied out of a build log, and `plugin-lock` fails CI if the two drift apart.

`package.json` ranges still mean what they always meant, but they cannot be
resolved *inside* the build: Nix builds have no network, so npm/pnpm would
have to walk `^1.2.3` against a registry that is unreachable, and the result
would have to be hashed anyway. The range therefore applies when **you**
regenerate the lock, and the lock — not the range — is what the sandbox
consumes. Plugins that ship their own lockfile, or have no runtime
dependencies at all, need nothing extra.

Pitfalls worth knowing, because both are silent:

- the argument is `pluginLock`, not `lock`. nixpkgs has a `pkgs.lock`, and
  `callPackage` injects it into any argument of that name — the same trap that
  once put nixpkgs' `src` (a throw alias) and `commit` (the `commit-4.x`
  editor) into the harness derivation.
- `npmVersion = "latest"` needs a lock to resolve it; without one it is an
  evaluation error rather than a build against whatever the tag happens to
  point at today.

For a local compatibility run against published plugins, the cases are
scratch files under the gitignored `.prefetch/`:

```console
$ mkdir -p .prefetch/cases .prefetch/locks
$ cat > .prefetch/cases/example.sh <<'EOF'
NAME=dsh-context
VERSION=0.73.3
URL=https://registry.npmjs.org/dsh-context/-/dsh-context-0.73.3.tgz
EOF
$ ./test/plugins/driver.sh .prefetch/cases/example.sh
NAME                           PASS
```

Known limits of the builder (independent of any fixture):

- a plugin built from **source** compiles against its peers (`@deepseek-ai/*`,
  cordis); `mkDshPlugin` does not inject a dsh installation into
  `node_modules`, so prefer the published tarball when one exists,
- plugins whose `build` script runs a harness that needs a live dsh
  (`verify:build`) must point `npmBuildScript` at a plain compile script.

## Repository layout

Structured like nixvim: thin `flake.nix` (flake-parts), output wiring in
`flake-modules/`, internal helpers in `lib/`, package builders in `pkgs/`,
and the NixOS/HM modules in `modules/`. Index generation and Discover
format-1 validation live in the separate
[`WangYiBen0/dsh-plugin-index`](https://github.com/WangYiBen0/dsh-plugin-index)
repository; this repo vendors its published snapshot and owns the lock and
builders.

| Path | Purpose |
| --- | --- |
| `flake.nix` | inputs + `flake-parts.lib.mkFlake`, nothing else |
| `flake-modules/` | output wiring: `packages.nix` (packages, apps, package sets), `overlays.nix`, `checks.nix`, `modules.nix` (NixOS/HM modules, `lib.mkDshPlugin`), `lib.nix` (exposes `lib/` as module args) |
| `lib/default.nix` | internal helpers: release list, version-name sanitizing, `mkDshPackageSet`, static requirement/range evaluation |
| `pkgs/deepseek-harness.nix` | the deepseek-harness package (version + hashes parameterized) |
| `pkgs/mkDshPlugin.nix` | npm/GitHub → dsh plugin package builder |
| `pkgs/plugins.index.json` | vendored Discover format-1 snapshot published by `WangYiBen0/dsh-plugin-index` (synced by action) |
| `pkgs/dsh-plugin-index-declarations.nix` | index → pinned `github` declarations adapter |
| `pkgs/dsh-plugin-declarations.nix` | hand-maintained fixtures and local catalog additions (what a plugin is, no hashes) |
| `pkgs/dsh-plugin-catalog.nix` | merged default catalog: vendored index + hand-maintained declarations |
| `pkgs/plugins.lock.json`, `pkgs/plugin-locks/` | generated pins for the catalog (versions, hashes, manifests, resolved dependency trees) |
| `scripts/lock-dsh-plugins.py` | regenerates the plugin lock |
| `test/plugins/driver.sh` | generic driver for real-plugin compatibility runs (cases live in `.prefetch/`, never committed) |
| `test/vm-modules.nix` | NixOS VM test behind `checks.<system>.dsh-modules-vm` |
| `test/minimal-plugin/`, `test/npm-plugin/`, `test/npm-workspace-plugin/`, `test/workspace-plugin/`, `test/peer-plugin/` | fixtures for the four `mkDshPlugin` packaging paths and manifest-derived requirements |
| `pkgs/dsh-plugin-registry.nix`, `pkgs/dsh-registry-writer.js` | static npm registry tree for the default catalog |
| `pkgs/completions/` | bash/zsh/fish scripts plus the check that drives each shell |
| `pkgs/versions.json` | the release hash list (append-only, action-maintained) |
| `pkgs/git.json` | the moving pin for `dshPackageSets.git` (action-maintained) |
| `modules/options.nix` | shared `programs.dsh` options |
| `modules/nixos.nix` | NixOS module (activation sync, user service) |
| `modules/home-manager.nix` | Home Manager module (activation sync, user service) |
| `modules/dsh-profile.nix` | profile-directory template derivation builder |
| `modules/dsh-profile-writer.js` | writes a profile's `package.json`, `cordis.patch.yml` and `pnpm-workspace.yaml` |
| `modules/profile-range-assertions.nix` | `dshVersionRange` assertion for the NixOS module |
| `modules/profile-sync.nix` | store template → writable profile directory sync |
| `scripts/prefetch-dsh-version.sh` | hash computation for a release (`--git` for the branch head) |
| `scripts/merge-versions.py` | versions.json merge helper |
| `scripts/merge-git.py` | refreshes the `git` pin in place |
| `.github/workflows/update-plugins.yml` | daily snapshot fetch from `WangYiBen0/dsh-plugin-index`, lock refresh and pull request (action-maintained) |
