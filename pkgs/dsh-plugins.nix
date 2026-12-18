# Default dsh plugin catalog: declarations turned into plugin packages and
# pinned by the generated lock.
#
# The split is deliberate. The declaration says *what* a plugin is — its npm
# name, the tag or repository head it tracks, where its source tree lives. The
# lock says *which bytes*: resolved version, tarball or tree hash,
# dependency-store hash, and the resolved dependency tree for a plugin that
# needs one. Bumping a plugin is therefore one regeneration:
#
#   ./scripts/lock-dsh-plugins.py
#
# Hashes are never typed here. See `pkgs/mkDshPlugin.nix` for the arguments;
# this file only supplies `pluginLock` and `lockKey`.
#
# The same machinery is the downstream entry point: pass `declarations` (an
# attrset, or a path to a file holding one) and `pluginLock` to consume a
# catalog of your own — declare plugins, run the generator, and nothing that
# names a hash is ever hand-written.
{
  pkgs,
  lib ? pkgs.lib,
  # The generated pin file. Overridable so the lock generator can evaluate
  # against a stub and read back the hash Nix expects.
  pluginLock ? ./plugins.lock.json,
  # What the plugins *are*: the default catalog (generated index + local
  # declarations) by default, or any attrset (or path to a file holding one)
  # of declarations of the same shape.
  declarations ? import ./dsh-plugin-catalog.nix,
}:

let
  rawDecls = if builtins.isAttrs declarations then declarations else import declarations;
  lockData =
    if builtins.isAttrs pluginLock
    then pluginLock
    else builtins.fromJSON (builtins.readFile pluginLock);
  # A generated catalog can contain a genuine plugin whose offline packaging
  # cannot be resolved yet (no lockfile, a failing build probe, a transient
  # fetch failure). The lock records those under `skipped`; they are retried
  # by the next lock generation and stay out of the buildable catalog until
  # they have an entry, instead of breaking evaluation of every other plugin.
  skipped = lockData.skipped or { };
  decls = lib.filterAttrs (name: _: !(builtins.hasAttr name skipped)) rawDecls;

  # A `github` declaration may name its repo as "owner/repo" or
  # `{ owner, repo; }`; the optional `branch` names what to *track* and is
  # consumed by the generator — by the time the declaration reaches this
  # builder the lock has frozen the head, so the branch is irrelevant here.
  normalizeGithub =
    gh:
    if builtins.isString gh
    then
      let
        parts = lib.splitString "/" gh;
      in
      {
        owner = lib.head parts;
        repo = lib.elemAt parts 1;
      }
    else
      { owner = gh.owner; repo = gh.repo; };

  # A `github` declaration builds from the tree the lock froze. The fetcher
  # stays out of the declaration on purpose: rev and hash are *data* the
  # generator owns, so tracking a moving head is a regeneration, not an edit.
  # `fetchSubmodules = true` (a sibling of `github` in the declaration) makes
  # the fetch pull git submodules too — the generator freezes the hash of the
  # submodule-complete tree, so the same tree the lock describes is what
  # builds here.
  githubSource =
    key: gh: submodules:
    let
      entry =
        lockData.plugins.${key} or (throw ''
          dsh-plugins.nix: ${key} tracks github:${(normalizeGithub gh).owner}/${
            (normalizeGithub gh).repo
          }, but the lock has no entry for it. Regenerate the lock:
            scripts/lock-dsh-plugins.py  (or `nix run github:WangYiBen0/deepseek-harnix#update-plugin-lock`)'');
      repo = normalizeGithub gh;
    in
    pkgs.fetchFromGitHub (
      {
        inherit (repo) owner repo;
        rev = entry.rev or (throw "dsh-plugins.nix: lock entry ${key} has no `rev`");
        hash = entry.hash or (throw "dsh-plugins.nix: lock entry ${key} has no `hash`");
      }
      // lib.optionalAttrs submodules { fetchSubmodules = true; }
    );

  mk =
    key: declaration:
    let
      # A registry declaration defaults to the ecosystem's naming convention,
      # `dsh-<key>`; a source or github declaration builds from its own
      # fetcher and carries no npmName at all.
      npmName =
        if declaration ? source || declaration ? github then
          declaration.npmName or null
        else
          declaration.npmName or "dsh-${key}";
      lockEntry = lockData.plugins.${key} or { };
      pluginManifest = lockEntry.manifest or null;
      # Resolve a generated `package-lock.json` against the lock's directory
      # here, while `pluginLock` is still the path. The builder then receives
      # the parsed lock attrset shared by the whole catalog, instead of every
      # plugin re-reading and re-parsing the multi-megabyte JSON.
      npmLockfileResolved =
        if !(lockEntry ? npmLockfile) then
          null
        else if builtins.isPath pluginLock then
          dirOf pluginLock + "/${lockEntry.npmLockfile}"
        else
          throw "dsh-plugins.nix: ${key} needs a generated npmLockfile, so pluginLock must be a path";
      # A monorepo can keep its workspace lockfile in a subdirectory (for
      # example `plugins/` while the package is `plugins/dsh`). The generator
      # records that root as `workspaceDir`; root the fetched tree there and
      # make packageDir relative to it, so mkDshPlugin sees the lockfile.
      workspaceDir = lockEntry.workspaceDir or null;
      githubTree =
        if declaration ? github then
          githubSource key declaration.github (declaration.fetchSubmodules or false)
        else
          null;
      buildSource =
        if githubTree == null then
          null
        else if workspaceDir != null then
          "${githubTree}/${workspaceDir}"
        else
          githubTree;
      effectivePackageDir =
        if workspaceDir == null then
          declaration.packageDir or null
        else if !(declaration ? packageDir) || declaration.packageDir == workspaceDir then
          null
        else if lib.hasPrefix "${workspaceDir}/" declaration.packageDir then
          lib.removePrefix "${workspaceDir}/" declaration.packageDir
        else
          throw "dsh-plugins.nix: ${key} declares packageDir ${declaration.packageDir} outside workspaceDir ${workspaceDir}";
      # A `nestedPnpmDir` declaration builds against an *offline store* the
      # plugin's own build script installs into (a vendored git submodule
      # workspace with its own lockfile). The generator probes that store and
      # pins `nestedPnpmDepsHash`; rebuild the fetcher from the pin here, on
      # the same tree the `github` entry froze — fetchSubmodules included,
      # because the nested workspace *is* submodule content.
      nestedDeps =
        if !(declaration ? nestedPnpmDir) then
          null
        else
          pkgs.fetchPnpmDeps {
            pname = "dsh-plugin-${key}-nested-store";
            version = "0";
            src = "${githubTree}/${declaration.nestedPnpmDir}";
            pnpm = pkgs.pnpm_11;
            fetcherVersion = 4;
            hash =
              lockData.plugins.${key}.nestedPnpmDepsHash or (throw ''
                dsh-plugins.nix: ${key} declares nestedPnpmDir, but the lock has
                no `nestedPnpmDepsHash` for it. Regenerate the lock:
                  scripts/lock-dsh-plugins.py (or `nix run …#update-plugin-lock`)'');
          };
    in
    pkgs.callPackage ./mkDshPlugin.nix (
      # Generator-only resolution fields never reach mkDshPlugin.
      (builtins.removeAttrs declaration [
        "github"
        "npmVersionRange"
        "npmVersionRegex"
        "fetchSubmodules"
        "packageDir"
      ])
      // (lib.optionalAttrs (declaration ? github) {
        source = buildSource;
      })
      // (lib.optionalAttrs (effectivePackageDir != null) {
        packageDir = effectivePackageDir;
      })
      // (lib.optionalAttrs (nestedDeps != null) {
        nestedPnpmDeps = nestedDeps;
      })
      // (lib.optionalAttrs (pluginManifest != null) {
        inherit pluginManifest;
      })
      // (lib.optionalAttrs (npmLockfileResolved != null) {
        npmLockfile = npmLockfileResolved;
      })
      // {
        inherit npmName;
        pluginLock = lockData;
        lockKey = key;
      }
    );
in
lib.mapAttrs mk decls
