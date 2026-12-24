{ lib, flakelib, inputs, config, ... }:

let
  pkgsFor = system: inputs.nixpkgs.legacyPackages.${system};
  catalogFor = pkgs: import ../pkgs/dsh-plugins.nix { inherit pkgs; };

  # The single generator for release-keyed derivations. It takes the version
  # string, so nothing is instantiated until a caller actually asks for that
  # version: no attribute set of pre-built packages has to be materialised,
  # and `nix flake check` / `nix flake show` never walk a growing catalogue.
  packageSetFor =
    pkgs: version:
    let
      entry = lib.findFirst (release: release.version == version) null flakelib.releases;
    in
    if entry == null then
      throw "deepseek-harnix: unknown dsh release '${version}'. Known versions: ${
        lib.concatStringsSep ", " (map (release: release.version) flakelib.releases)
      }"
    else
      flakelib.mkDshPackageSet pkgs entry;

  upperFirst =
    s: (lib.toUpper (builtins.substring 0 1 s)) + (builtins.substring 1 (builtins.stringLength s) s);

  # The default plugin catalog as a nested attrset, keyed the way npm names
  # are: `@scope/package` becomes `<scope>.<package>`, and unscoped packages
  # live under `unscoped.<package>`. Keeping the scope as an attribute level
  # (rather than flattening to `dsh-plugin-<slug>`) avoids collisions between
  # `@dsh/plugin-manager` and `dsh-plugin-manager`, and keeps an unscoped
  # plugin named like a scope (`dsh-ssh` / `@dsh-ssh/dsh-ssh`) addressable
  # without a hash suffix.
  pluginTreeFor =
    pkgs:
    let
      catalog = catalogFor pkgs;
      isScoped = key: lib.hasPrefix "@" key;
      scoped = lib.filterAttrs (key: _: isScoped key) catalog;
      unscoped = lib.filterAttrs (key: _: !isScoped key) catalog;
      splitScoped =
        key:
        let
          parts = lib.splitString "/" (lib.removePrefix "@" key);
        in
        {
          scope = lib.head parts;
          package = lib.elemAt parts 1;
        };
      scopedTree = lib.foldl' (
        acc: key:
        let
          inherit (splitScoped key) scope package;
        in
        acc
        // {
          ${scope} = (acc.${scope} or { }) // { ${package} = catalog.${key}; };
        }
      ) { } (builtins.attrNames scoped);
    in
    if scopedTree ? unscoped then
      throw "packages.nix: a plugin scope literally named `unscoped` collides with the unscoped namespace"
    else
      scopedTree // { unscoped = unscoped; };

  # The `git` package set: the pinned head of the upstream branch (see
  # pkgs/unstable.json), so this builds the git repository rather than a
  # released tag. It used to be spelled `unstable`; the name says what the
  # source *is* rather than how reliable it is.
  gitSetFor = pkgs: flakelib.mkDshPackageSet pkgs flakelib.gitRelease;

  channels = [ "stable" "rc" "beta" "alpha" ];

  # latestStable / latestRc / latestBeta / latestAlpha — only when the
  # channel has a release.
  channelSets = pkgs: lib.listToAttrs (
    lib.concatMap (
      channel:
      let
        entry = flakelib.latestOf channel;
      in
      lib.optional (entry != null) (
        lib.nameValuePair "latest${upperFirst channel}" (flakelib.mkDshPackageSet pkgs entry)
      )
    ) channels
  );

  # The same channel shortcuts as real, individually nameable packages.
  # `nix flake show` only ever prints derivations, so anything buried in an
  # attribute set of attribute sets — `dshPackageSets` — is invisible to it
  # (no `--legacy` flag changes that: plain attrsets are not recursed into).
  # One alias per channel plus the branch head keeps `packages` O(channels),
  # never O(releases), and every alias resolves to the same derivation as its
  # version, so `nix flake check` still builds each distinct release once.
  channelPackages =
    pkgs:
    lib.listToAttrs (
      lib.concatMap (
        channel:
        let
          entry = flakelib.latestOf channel;
        in
        lib.optional (entry != null) (
          lib.nameValuePair "deepseek-harness-${channel}" (flakelib.mkDshPackageSet pkgs entry).deepseek-harness
        )
      ) channels
    );
in
{
  flake = {
    # Per-release package sets and the default plugin catalog are plain data,
    # not derivations, so they live under `legacyPackages` — the flake schema
    # has no slot for them, and inventing a top-level output makes
    # `nix flake show` render it as "unknown" and flake checkers warn.
    #
    # Every entry below is a thunk: `dshPackageSet` is a function, and the
    # attrset is built by mapping it over the version list, so referencing one
    # version evaluates one release — never the whole catalogue.
    #
    # One entry per declared system, not just the machine doing the
    # evaluating: `nix flake check` (and the CI job that reviews the macOS
    # outputs on Linux) has to be able to read the attribute set for a system
    # it is not running on. Each system's `pkgs` is still only forced when
    # something asks for it.
    legacyPackages = lib.genAttrs config.systems (
      system:
      let
        pkgs = pkgsFor system;
      in
      {
        dshPackageSet = packageSetFor pkgs;

        dshPackage = version: (packageSetFor pkgs version).deepseek-harness;

        dshPackageSets = {
          latest = flakelib.mkDshPackageSet pkgs (flakelib.latestOf "any");
          git = gitSetFor pkgs;
        } // channelSets pkgs // lib.listToAttrs (
          map (release: lib.nameValuePair release.version (packageSetFor pkgs release.version)) flakelib.releases
        );

        # Nested by npm scope/package: scoped plugins are
        # `dshPlugins.<scope>.<package>` (for example
        # `dshPlugins.dsh.plugin-manager`), unscoped ones
        # `dshPlugins.unscoped.<package>`.
        dshPlugins = pluginTreeFor pkgs;
      }
    );
  };

  perSystem =
    { pkgs, config, ... }:
    {
      # Every *versioned* derivation is generated on demand through
      # `legacyPackages.<system>.dshPackageSet`, so `packages` never grows with
      # the release list. What lives here is the default release, the branch
      # head, and one alias per channel: `nix flake show` cannot print an
      # attribute set, and a shortcut that cannot be discovered is not much of
      # a shortcut.
      packages = {
        deepseek-harness = (flakelib.mkDshPackageSet pkgs flakelib.defaultRelease).deepseek-harness;
        default = config.packages.deepseek-harness;
        deepseek-harness-git = (gitSetFor pkgs).deepseek-harness;

        # Static npm registry tree built from the default catalog — the
        # plugin-manager "subscription link".
        dsh-plugin-registry = pkgs.callPackage ../pkgs/dsh-plugin-registry.nix {
          plugins = catalogFor pkgs;
        };
      }
      # One alias per channel plus the branch head keeps `packages` small:
      # per-release sets and the plugin catalog stay under `legacyPackages`
      # (see above). The catalog has thousands of entries, so exposing each
      # plugin here would make `nix flake show`/`check` enumerate them all.
      // channelPackages pkgs;

      apps = {
        dsh = {
          type = "app";
          program = "${config.packages.deepseek-harness}/bin/dsh";
        };
        # Regenerate a plugin lock (this repo's catalog by default; a
        # downstream catalog points --declarations/--lock at its own files).
        # The script lives in the store copy of this flake under `nix run`,
        # where its own path is not the flake root — hence --flake-root.
        update-plugin-lock = {
          type = "app";
          program = toString (
            pkgs.writeShellScript "update-plugin-lock" ''
              exec ${pkgs.python3}/bin/python3 ${../scripts/lock-dsh-plugins.py} \
                --flake-root ${../.} "$@"
            ''
          );
        };
        default = config.apps.dsh;
      };
    };
}
