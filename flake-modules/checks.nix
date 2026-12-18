{
  lib,
  flakelib,
  self,
  ...
}:

{
  perSystem =
    { pkgs, ... }:
    let
      set = flakelib.mkDshPackageSet pkgs flakelib.defaultRelease;
      gitSet = flakelib.mkDshPackageSet pkgs flakelib.gitRelease;
      e2ePlugin = set.mkDshPlugin { source = ../test/minimal-plugin; };
      e2eHarness = set.deepseek-harness.override { pluginList = [ e2ePlugin ]; };
      e2eProfileCfg = {
        includeBase = true;
        bundles = [ ];
        plugins = [ e2ePlugin ];
        disabledPlugins = [ ];
        patches = [ ];
        seedPatches = [ ];
        template = null;
      };
      e2eSync = import ../modules/profile-sync.nix {
        inherit pkgs lib;
        dshHome = "$DSH_HOME";
        dshVersion = set.version;
        profiles = {
          e2e = e2eProfileCfg;
        };
      };

      # Real NixOS VM run of the NixOS module; see test/vm-modules.nix.
      # Resolved through `self` rather than a relative path: the module path
      # is passed straight to NixOS, whose module system rejects a path that
      # arrives as a bare relative import from a spliced source tree.
      vmTest = import ../test/vm-modules.nix {
        inherit lib pkgs;
        module = ../modules/nixos.nix;
        # The real harness, so the VM run exercises the actual tool surface.
        harness = e2eHarness;
      };
    in
    {
      checks = {
        # mkDshPlugin through every supported packaging path.
        mkDshPlugin-npm =
          pkgs.runCommand "dsh-mkplugin-npm-check"
            {
              plugin = set.mkDshPlugin {
                source = ../test/npm-plugin;
                npmDepsHash = "sha256-YvMlco6yhkcHf9gQBU9nCmUrHZ9EG/TpmOPM3a/V5D4=";
                dshVersionRange = ">=0.2.1-alpha.1 <0.3";
              };
            }
            ''
              test -f $plugin/package.json
              test -f $plugin/dist/marker.js
              test -f $plugin/cordis.patch.yml
              test -d $plugin/node_modules/js-yaml
              echo $plugin > $out
            '';

        mkDshPlugin-npm-workspace =
          pkgs.runCommand "dsh-mkplugin-npm-workspace-check"
            {
              plugin = set.mkDshPlugin {
                source = ../test/npm-workspace-plugin;
                packageDir = "packages/persona";
                npmDepsHash = "sha256-2cpfzNGyUusbyeXXpOUfpt7JyLoAy+QIUp2pXAu58Bo=";
              };
            }
            ''
              test -f $plugin/package.json
              test -f $plugin/dist/marker.js
              grep -q NIX-DSH-PLUGIN-NPM-WORKSPACE-MARKER $plugin/dist/marker.js
              # Dependencies are hoisted into the workspace root's node_modules;
              # the member output has to carry a self-contained copy.
              test -f $plugin/node_modules/js-yaml/package.json
              echo $plugin > $out
            '';

        mkDshPlugin-pnpm-workspace =
          pkgs.runCommand "dsh-mkplugin-pnpm-workspace-check"
            {
              plugin = set.mkDshPlugin {
                source = ../test/workspace-plugin;
                packageDir = "packages/persona";
                pnpmDepsHash = "sha256-8w0PxLScmoAsePC+lUMGbieXl+TKWcndrvOKnBY+B2A=";
              };
            }
            ''
              test -f $plugin/package.json
              test -f $plugin/lib/index.js
              grep -q persona $plugin/lib/index.js
              test -d $plugin/node_modules/js-yaml
              echo $plugin > $out
            '';

        # The generated Discover index is validated in-tree so a scanner
        # regression fails CI even before the lock or registry is evaluated.
        plugin-index =
          pkgs.runCommand "dsh-plugin-index-check"
            {
              nativeBuildInputs = [ pkgs.python3 ];
            }
            ''
              python3 ${../scripts/check-plugin-index.py} ${../pkgs/plugins.index.json}
              touch $out
            '';

        # The default catalog turns into a servable npm registry tree.
        plugin-registry =
          pkgs.runCommand "dsh-plugin-registry-check"
            {
              registry = pkgs.callPackage ../pkgs/dsh-plugin-registry.nix {
                plugins = {
                  inherit (import ../pkgs/dsh-plugins.nix { inherit pkgs; }) test-persona;
                };
              };
            }
            ''
              test -f $registry/catalog.json
              test -f $registry/dsh-test-persona/index.json
              test -f $registry/dsh-test-persona/-/dsh-test-persona-1.0.0.tgz
              grep -q '"engines"' $registry/dsh-test-persona/index.json
              grep -q 'sha512-' $registry/dsh-test-persona/index.json
              echo $registry > $out
            '';

        # The static dsh-version-range gate: accepts matching ranges,
        # rejects (at evaluation time) non-matching ones.
        range-eval =
          let
            ok = flakelib.dshSatisfiesRange "0.2.1-rc.2" ">=0.2.1-alpha.1, <0.3";
            caret = flakelib.dshSatisfiesRange "0.2.1-rc.2" "^0.2.0";
            tilde = flakelib.dshSatisfiesRange "0.2.1-rc.2" "~0.2.0";
            # tryEval only reaches weak head normal form, so force the
            # derivation path — where the range assert actually fires.
            badPlugin = set.mkDshPlugin {
              source = ../test/minimal-plugin;
              dshVersionRange = ">=99.0";
            };
            goodPlugin = set.mkDshPlugin {
              source = ../test/minimal-plugin;
              dshVersionRange = ">=0.2.1-alpha.1 <0.3";
            };
            blocked = builtins.tryEval ((set.withPlugins [ badPlugin ]).drvPath);
            # The same gate must hold for a bare `.override`, which never
            # passes through `withPlugins` — the package checks its own
            # `pluginList`, so bypassing the helper cannot bypass the check.
            blockedOverride = builtins.tryEval (
              (set.deepseek-harness.override { pluginList = [ badPlugin ]; }).drvPath
            );
            allowedOverride = builtins.tryEval (
              (set.deepseek-harness.override { pluginList = [ goodPlugin ]; }).drvPath
            );
          in
          pkgs.runCommand "dsh-range-eval-check"
            {
              expectOk = if ok then 1 else 0;
              expectCaret = if caret then 1 else 0;
              expectTilde = if tilde then 1 else 0;
              expectBlocked = if blocked.success then 1 else 0;
              expectBlockedOverride = if blockedOverride.success then 1 else 0;
              expectAllowedOverride = if allowedOverride.success then 1 else 0;
              passAsFile = [
                "expectOk"
                "expectCaret"
                "expectTilde"
                "expectBlocked"
                "expectBlockedOverride"
                "expectAllowedOverride"
              ];
            }
            ''
              test "$(cat $expectOkPath)" = 1
              test "$(cat $expectCaretPath)" = 1
              test "$(cat $expectTildePath)" = 1
              test "$(cat $expectBlockedPath)" = 0
              test "$(cat $expectBlockedOverridePath)" = 0
              test "$(cat $expectAllowedOverridePath)" = 1
              echo ok > $out
            '';

        versions-json =
          pkgs.runCommand "dsh-versions-json-eval"
            {
              names = lib.concatStringsSep "\n" (map (e: e.version) flakelib.releases);
              passAsFile = [ "names" ];
            }
            ''
              test -s $namesPath
              grep -q '${flakelib.defaultRelease.version}' $namesPath
              echo "$namesPath" > $out
            '';

        # The update workflow rewrites pkgs/git.json unattended, so its
        # shape is checked here rather than trusted: a malformed pin would
        # otherwise only show up as a confusing failure in someone's build.
        git-pin =
          pkgs.runCommand "dsh-git-pin-eval"
            {
              nativeBuildInputs = [ pkgs.jq ];
              pin = builtins.toJSON flakelib.gitRelease;
              # What the package actually fetches. `version` alone would select
              # the tag archive of the latest release, which is exactly the bug
              # this guards against.
              srcUrl = gitSet.deepseek-harness.src.url;
              passAsFile = [
                "pin"
                "srcUrl"
              ];
            }
            ''
              jq -e '.commit | test("^[0-9a-f]{40}$")' "$pinPath" > /dev/null
              jq -e '.version | length > 0' "$pinPath" > /dev/null
              commit=$(jq -r .commit "$pinPath")
              grep -q "$commit" "$srcUrlPath"
              case "$(cat "$srcUrlPath")" in
                */archive/refs/tags/*) echo "git source is a release tag archive" >&2; exit 1 ;;
              esac
              echo "$pinPath" > $out
            '';

        plugin-e2e =
          pkgs.runCommand "dsh-plugin-e2e"
            {
              nativeBuildInputs = [ e2eHarness ];
            }
            ''
              export HOME=$TMPDIR
              export DSH_HOME=$TMPDIR/dsh-home

              ${e2eSync.activation}

              status=0
              ${e2eHarness}/bin/dsh --profile e2e --dump-default-config > dump.out 2> dump.err || status=$?
              if [ "$status" -ne 0 ]; then
                echo "dsh --dump-default-config failed ($status):" >&2
                cat dump.err dump.out >&2
                exit 1
              fi
              if ! grep -q "dsh-test-persona" dump.out; then
                echo "profile did not mount the Nix-built plugin; dump:" >&2
                cat dump.out dump.err >&2
                exit 1
              fi
              if ! grep -q "NIX-DSH-PLUGIN-E2E-MARKER" dump.out; then
                echo "plugin patch layer did not apply; dump:" >&2
                cat dump.out dump.err >&2
                exit 1
              fi
              cp dump.out $out
            '';

      }
      # Home Manager's systemd option only exists on Linux, so this check
      # (which asserts on the generated unit) is Linux-only too.
      // lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux {
        # Runtime behaviour in a real NixOS: `$HOME` expansion, seeded patch
        # layers surviving a rebuild, and the web unit actually starting.
        #
        # `runNixOSTest` yields the *test driver's* attribute set (it carries
        # `drvPath`, `nodes`, `containers`, …), and `checks` entries have to be
        # derivations, so the run is wrapped in one. The wrapper's output is
        # the driver's log, which makes a failing test readable from
        # `nix log`.
        dsh-modules-vm = pkgs.runCommand "dsh-modules-vm-check" { } ''
          cp -r ${vmTest} $out
        '';
      }
      # Import-from-derivation cannot build a *foreign* system's derivation:
      # reading a registry tarball's package.json runs a per-system build at
      # evaluation time, so a machine can only evaluate this check for its own
      # system. `nix flake check --all-systems` evaluates every system from one
      # machine, so the check can exist for exactly one system — one the CI
      # evaluator runs. That is why it is pinned to x86_64-linux and why the
      # native aarch64 job builds every check *except* this one. The gate is a
      # constant comparison on purpose: `builtins.currentSystem` does not exist
      # in a pure evaluation (which is what `nix flake check` is), so gating on
      # it would silently drop the check from CI instead of keeping it.
      // lib.optionalAttrs (pkgs.stdenv.hostPlatform.system == "x86_64-linux") {
        mkDshPlugin-npm-registry =
          pkgs.runCommand "dsh-mkplugin-npm-registry-check"
            {
              plugin = set.mkDshPlugin {
                npmName = "ms";
                npmVersion = "2.1.3";
                hash = "sha256-9mFuFeUw7VUvnaotPOcZY5R8a8fJjJtk/T5nP9AmIsY=";
              };
            }
            ''
              test -f $plugin/package.json
              grep -q '"name": "ms"' $plugin/package.json
              echo $plugin > $out
            '';
        # The lock is what makes a declaration with no version and no hash
        # buildable: `npmVersion = "latest"` resolves through
        # `pkgs/plugins.lock.json`, so the call site stays DRY while the build
        # stays reproducible. Both halves are asserted, because either one
        # alone can regress silently — a missing `hash` falls back to the
        # placeholder, and a lock that is ignored still builds (from the
        # argument) while quietly no longer pinning anything.
        plugin-lock =
          let
            # The declaration keys, not the lock's own: comparing the lock
            # against itself would assert nothing. A declaration the lock
            # records under `skipped` (a genuine plugin that cannot be pinned
            # offline yet) is not in the buildable catalog, so exclude it from
            # the expected lock keys — but a skipped marker must still name a
            # declaration that exists.
            catalog = import ../pkgs/dsh-plugin-catalog.nix;
            lockData = builtins.fromJSON (builtins.readFile ../pkgs/plugins.lock.json);
            skipped = lockData.skipped or { };
            declarationKeys = builtins.filter (
              name: !(builtins.hasAttr name skipped)
            ) (builtins.attrNames catalog);
            skippedKnown = builtins.all (name: builtins.hasAttr name catalog) (
              builtins.attrNames skipped
            );
            resolved = set.mkDshPlugin {
              npmName = "ms";
              npmVersion = "latest";
              pluginLock = ../test/plugin-lock.json;
            };
            resolvedFromRepoLock = (import ../pkgs/dsh-plugins.nix { inherit pkgs; }).test-persona;
            # The catalog is also exposed as native flake packages, not just
            # as `legacyPackages.dshPlugins` or registry tarballs. Every
            # generated package name is a plain attr-safe slug.
            nativePackages = self.packages.${pkgs.stdenv.hostPlatform.system};
            nativeFixture = nativePackages.dsh-plugin-test-persona;
            pluginPackageNames = builtins.filter (
              n: lib.hasPrefix "dsh-plugin-" n
            ) (builtins.attrNames nativePackages);
            nativeNamesValid = builtins.all (
              n: builtins.match "[A-Za-z0-9_-]+" n != null
            ) pluginPackageNames;
            # An entry the lock does not know must fail at evaluation time,
            # naming the key and the generator, rather than fall through to a
            # placeholder hash and fail 20 minutes into a build.
            unknownKey = builtins.tryEval (
              (set.mkDshPlugin {
                npmName = "ms";
                pluginLock = ../test/plugin-lock.json;
                lockKey = "definitely-not-in-the-lock";
              }).drvPath
            );
            # `latest` with no lock has nothing to resolve it, so it must fail
            # at evaluation time instead of fetching an unrelated tag.
            latestWithoutLock = builtins.tryEval (
              (set.mkDshPlugin { npmName = "ms"; npmVersion = "latest"; }).drvPath
            );
          in
          assert nativeNamesValid;
          pkgs.runCommand "dsh-plugin-lock-check"
            {
              nativeBuildInputs = [ pkgs.jq ];
              inherit resolvedFromRepoLock nativeFixture;
              resolvedVersion = resolved.npmVersion;
              resolvedName = resolved.npmName;
              declarationKeysJson = builtins.toJSON declarationKeys;
              unknownBlocked = if unknownKey.success then "0" else "1";
              latestBlocked = if latestWithoutLock.success then "0" else "1";
              skippedKnown = if skippedKnown then "1" else "0";
              passAsFile = [ "declarationKeysJson" ];
            }
            ''
              # The published `latest` tag resolved to the frozen version.
              test "$resolvedVersion" = "2.1.3"
              test "$resolvedName" = "ms"
              # …from the lock, not from the call site: the declaration names
              # no version and no hash.
              jq -e '.plugins.ms.version == "2.1.3"' ${../test/plugin-lock.json} > /dev/null

              # The repository's own lock covers every declaration and
              # nothing else, so a new plugin without a regenerated lock (or a
              # stale entry) fails here instead of in a user's build. Compared
              # against the declarations — a lock trivially agrees with itself.
              jq -e --argjson keys "$(cat $declarationKeysJsonPath)" \
                '(.plugins | keys) == $keys' ${../pkgs/plugins.lock.json} > /dev/null
              test "$skippedKnown" = 1
              jq -e '((.plugins | keys) + ((.skipped // {}) | keys)) | length == (unique | length)' \
                ${../pkgs/plugins.lock.json} > /dev/null
              # Every entry carries a version; a Git-pinned entry also carries
              # its commit and source hash. Entries still awaiting dependency
              # enrichment must not pretend to have a store hash.
              jq -e 'all(.plugins[]; has("version"))' ${../pkgs/plugins.lock.json} > /dev/null
              jq -e 'all(.plugins[] | select(has("rev")); (.rev | test("^[0-9a-f]{40}$")) and (.hash | startswith("sha256-")))' ${../pkgs/plugins.lock.json} > /dev/null
              jq -e 'all(.plugins[] | select(.depsPending == true); (has("npmDepsHash") or has("pnpmDepsHash") or has("yarnDepsHash")) | not)' ${../pkgs/plugins.lock.json} > /dev/null

              # A plugin built from the repository lock came out of its entry,
              # and the same catalog entry is addressable as a native package.
              test -f $resolvedFromRepoLock/package.json
              grep -q '"name": "dsh-test-persona"' $resolvedFromRepoLock/package.json
              test -f $nativeFixture/package.json
              grep -q '"name": "dsh-test-persona"' $nativeFixture/package.json

              # Both unpinned shapes are evaluation errors, not builds that
              # quietly use a placeholder hash.
              test "$unknownBlocked" = 1
              test "$latestBlocked" = 1
              echo ok > $out
            '';
      }
      # Home Manager's systemd user options exist only on Linux, so this check
      # (which asserts on the generated unit) is Linux-only.
      // lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux {
        home-manager-module =
          let
            hmConfig =
              (self.inputs.home-manager.lib.homeManagerConfiguration {
                inherit pkgs;
                modules = [
                  ../modules/home-manager.nix
                  {
                    home = {
                      username = "e2e";
                      homeDirectory = "/home/e2e";
                      stateVersion = "25.05";
                    };
                    programs.dsh = {
                      enable = true;
                      # Pin the package so the check reuses the built e2e
                      # harness instead of pulling a fresh full build of the
                      # default.
                      package = e2eHarness;
                      profiles.e2e = e2eProfileCfg;
                      services.web.enable = true;
                    };
                  }
                ];
              }).config;
            activationText = hmConfig.home.activation.dshProfiles.data;
            webExecStart = hmConfig.systemd.user.services."dsh-web".Service.ExecStart;
          in
          pkgs.runCommand "dsh-home-manager-eval"
            {
              inherit activationText webExecStart;
              passAsFile = [
                "activationText"
                "webExecStart"
              ];
            }
            ''
              grep -q 'dsh_sync_profile e2e' "$activationTextPath"
              grep -q 'dsh-profile-e2e' "$activationTextPath"
              grep -q 'bin/dsh --profile web' "$webExecStartPath"
              grep -q -- '--no-open' "$webExecStartPath"
              echo "$activationTextPath" > $out
            '';
      };
    };
}
