# Internal helpers shared by the flake-modules output wiring.
{ lib }:

let
  # Compose the release-shaped entry for the branch head. The version stays
  # upstream's own string (so `dsh --version` and the version test are
  # truthful) and the commit is what distinguishes the build.
  gitRelease = {
    inherit (gitPin) version commit srcHash pnpmDepsHash;
    srcUrl = "https://github.com/deepseek-ai/deepseek-harness/archive/${gitPin.commit}.tar.gz";
    nameSuffix = "git-${builtins.substring 0 7 gitPin.commit}";
    git = true;
  };

  # curl flags for the commit-archive source fetch, shared by the derivation
  # and by `scripts/prefetch-dsh-version.sh` (which exports the same string as
  # `DSH_CURL_OPTS`, so the hash it computes is the hash the package builds).
  #
  # Tuned for a flaky path to github.com, because that is where this fetch
  # fails: a short connect timeout so a dead connection fails fast instead of
  # eating the whole retry budget, `--retry-all-errors` so a 5xx/429 is retried
  # too (plain `--retry` covers transport errors only), and a fixed
  # `--retry-delay` with a `--retry-max-time` cap so the backoff cannot turn
  # one bad fetch into a nine-minute step (run 42477950347: curl's exponential
  # default burned 255s sleeping and 270s stalling). The speed floor is a
  # liveness check, not a performance target — the old 10240 B/s over 30s
  # aborted the transfer before any data had arrived.
  srcCurlOpts = "--connect-timeout 10 --retry 8 --retry-all-errors --retry-delay 5 --retry-max-time 300 --speed-time 60 --speed-limit 1024";

  releases = (builtins.fromJSON (builtins.readFile ../pkgs/versions.json)).versions;

  # Tracking pin for the `git` package set (branch head, rewritten by the
  # update workflow), kept separate from the append-only release list.
  gitPin = builtins.fromJSON (builtins.readFile ../pkgs/git.json);

  toIntOr0 = s: if builtins.match "[0-9]+" s != null then lib.toInt s else 0;

  isNumeric = s: builtins.match "[0-9]+" s != null;

  # Split a version into comparable parts. Build metadata (`+…`) is ignored;
  # the first `-` separates the main version from the pre-release identifiers,
  # which may themselves contain `-` (so rejoin the tail instead of taking only
  # the first segment).
  versionInfo =
    v:
    let
      withoutBuild = lib.head (lib.splitString "+" v);
      dashParts = lib.splitString "-" withoutBuild;
      main = lib.head dashParts;
      pre = if lib.length dashParts > 1 then lib.concatStringsSep "-" (lib.tail dashParts) else "";
      preParts = if pre == "" then [ ] else lib.splitString "." pre;
      preHead = if preParts == [ ] then "" else lib.head preParts;
    in
    {
      mainNums = map toIntOr0 (lib.splitString "." main);
      pre = preParts;
      # Kept for `channelOf` / the release-channel helpers: the first
      # non-numeric identifier (`rc`, `alpha`, …) and its trailing number.
      preLabel = if isNumeric preHead then "" else preHead;
      preNum =
        if lib.length preParts > 1 && isNumeric (lib.elemAt preParts 1) then
          lib.toInt (lib.elemAt preParts 1)
        else
          0;
    };

  # alpha < beta < rc < stable; unknown labels rank as stable.
  preRankOf = l: { alpha = 0; beta = 1; rc = 2; }.${l} or 3;

  cmpNums =
    x: y:
    if x == [ ] && y == [ ] then 0
    else if x == [ ] then (if lib.head y == 0 then cmpNums [ ] (lib.tail y) else -1)
    else if y == [ ] then (if lib.head x == 0 then cmpNums (lib.tail x) [ ] else 1)
    else if lib.head x < lib.head y then -1
    else if lib.head x > lib.head y then 1
    else cmpNums (lib.tail x) (lib.tail y);

  # Semver pre-release identifiers: numeric identifiers compare numerically and
  # rank below alphanumeric ones; otherwise compare lexically. A shorter list
  # ranks below a longer one when every shared identifier is equal.
  comparePreId =
    a: b:
    if isNumeric a && isNumeric b then
      let
        x = lib.toInt a;
        y = lib.toInt b;
      in
      if x < y then -1 else if x > y then 1 else 0
    else if isNumeric a then
      -1
    else if isNumeric b then
      1
    else if a < b then
      -1
    else if a > b then
      1
    else
      0;

  # `xs`/`ys` are empty for a stable version and non-empty identifier lists
  # for a pre-release. A stable version outranks any pre-release of the same
  # main version; among pre-releases, a shorter identifier list is lower.
  comparePre =
    xs: ys:
    let
      identifiers =
        a: b:
        if a == [ ] && b == [ ] then
          0
        else if a == [ ] then
          -1
        else if b == [ ] then
          1
        else
          let
            c = comparePreId (lib.head a) (lib.head b);
          in
          if c != 0 then c else identifiers (lib.tail a) (lib.tail b);
    in
    if xs == [ ] && ys == [ ] then
      0
    else if xs == [ ] then
      # Stable (no pre-release identifiers) outranks `-anything`.
      1
    else if ys == [ ] then
      -1
    else
      identifiers xs ys;

  # Semver compare of two version strings: -1 / 0 / 1. A version without a
  # pre-release outranks the same version with one; `-0` is the lowest possible
  # pre-release, which is why node-semver uses `<next-0` as an upper bound.
  versionCompare =
    a: b:
    let
      ia = versionInfo a;
      ib = versionInfo b;
      mainCmp = cmpNums ia.mainNums ib.mainNums;
    in
    if mainCmp != 0 then mainCmp else comparePre ia.pre ib.pre;

  # "0.2.1-rc.2" → "rc"; "1.0.0" → "stable".
  channelOf = v: (versionInfo v).preLabel;

  # 0.2.1-rc.2 → 0_2_1_rc_2 (derivation-ish output names cannot contain dots).
  sanitizeVersion =
    v:
    lib.concatStrings (
      map (c: if builtins.match "[A-Za-z0-9]" c != null then c else "_") (lib.stringToCharacters v)
    );

  # Node-semver range subset for static plugin ↔ harness gating, matching
  # dsh's own admission (`semver.satisfies(version, range, {
  # includePrerelease = true; })`). Supported: whitespace-separated
  # comparators `>= > <= < =`, `^`, `~`/`~>`, `||` alternatives, `x`/`X`/`*`
  # wildcards and partial versions (`0.2`, `0.1.x`), and `a - b` hyphen
  # ranges. As with `semver.satisfies`, malformed or unsupported ranges are
  # unmet (`false`): fail closed at evaluation time instead of passing a
  # plugin whose requirement we cannot understand.
  dshSatisfiesRange =
    let
      isWildcard = s: s == "" || s == "*" || s == "x" || s == "X";
      isIdentifier = s: builtins.match "[0-9A-Za-z-]+" s != null;
      hasLeadingZero = s: isNumeric s && s != "0" && lib.hasPrefix "0" s;

      # Parse one (possibly partial) version target into numeric parts; `null`
      # marks a wildcard or omitted component. The pre-release identifiers are
      # kept verbatim (a `-` inside them is rejoined rather than truncated).
      parseTarget =
        target:
        let
          withoutV = if lib.hasPrefix "v" target then lib.removePrefix "v" target else target;
          plusParts = lib.splitString "+" withoutV;
          noBuild = lib.head plusParts;
          hasBuild = lib.length plusParts > 1;
          buildMeta = if hasBuild then lib.concatStringsSep "+" (lib.tail plusParts) else "";
          dashParts = lib.splitString "-" noBuild;
          hasDash = lib.length dashParts > 1;
          main = lib.head dashParts;
          pre = if hasDash then lib.concatStringsSep "-" (lib.tail dashParts) else "";
          preIds = if pre == "" then [ ] else lib.splitString "." pre;
          rawParts = lib.splitString "." main;
          partAt = i: lib.elemAt (rawParts ++ [ "" "" "" ]) i;
          parsePart =
            raw:
            if isWildcard raw then
              null
            else if isNumeric raw then
              if hasLeadingZero raw then
                throw "dshVersionRange: leading zero in version component ${builtins.toJSON raw} in ${builtins.toJSON target}"
              else
                lib.toInt raw
            else
              throw "dshVersionRange: cannot parse version component ${builtins.toJSON raw} in ${builtins.toJSON target}";
          invalidPreId = id: id == "" || !(isIdentifier id) || hasLeadingZero id;
        in
        if lib.length rawParts > 3 then
          throw "dshVersionRange: too many version components in ${builtins.toJSON target}"
        else if
          (hasDash && pre == "")
          || lib.any invalidPreId preIds
          || (
            hasBuild
            && (
              lib.length plusParts != 2
              || buildMeta == ""
              || lib.any (id: !(isIdentifier id)) (lib.splitString "." buildMeta)
            )
          )
        then
          throw "dshVersionRange: malformed version ${builtins.toJSON target}"
        else
          {
            major = parsePart (partAt 0);
            minor = parsePart (partAt 1);
            patch = parsePart (partAt 2);
            inherit pre;
            hasPre = pre != "";
          };

      parseTargetChecked =
        target:
        let
          t = parseTarget target;
          invalidOrder =
            (t.major == null && (t.minor != null || t.patch != null))
            || (t.minor == null && t.patch != null);
        in
        if invalidOrder then
          throw "dshVersionRange: wildcard components must be trailing in ${builtins.toJSON target}"
        else
          t;

      fullOf = t: "${toString t.major}.${toString t.minor}.${toString t.patch}";
      versionOf = t: if t.hasPre then "${fullOf t}-${t.pre}" else fullOf t;

      cmp = op: version: { inherit op version; };
      ge = version: cmp ">=" version;
      lt = version: cmp "<" version;
      nullSet = [ (lt "0.0.0-0") ];
      bumpMajor = M: "${toString (M + 1)}.0.0-0";
      bumpMinor = M: m: "${toString M}.${toString (m + 1)}.0-0";
      bumpPatch = M: m: p: "${toString M}.${toString m}.${toString (p + 1)}-0";

      # Caret: `^0.2.1-rc` => `>=0.2.1-rc <0.3.0-0`, `^0.0.1` =>
      # `>=0.0.1 <0.0.2-0`; partial versions take a `-0` lower bound so they
      # include that line's pre-releases just like node-semver's
      # `includePrerelease`.
      expandCaret =
        t:
        if t.major == null then
          [ ]
        else if t.minor == null then
          [ (ge "${toString t.major}.0.0-0") (lt (bumpMajor t.major)) ]
        else if t.patch == null then
          [
            (ge "${toString t.major}.${toString t.minor}.0-0")
            (lt (
              if t.major == 0 then
                bumpMinor t.major t.minor
              else
                bumpMajor t.major
            ))
          ]
        else
          [
            (ge (versionOf t))
            (lt (
              if t.major == 0 then
                if t.minor == 0 then
                  bumpPatch t.major t.minor t.patch
                else
                  bumpMinor t.major t.minor
              else
                bumpMajor t.major
            ))
          ];

      expandTilde =
        t:
        if t.major == null then
          [ ]
        else if t.minor == null then
          [ (ge "${toString t.major}.0.0-0") (lt (bumpMajor t.major)) ]
        else if t.patch == null then
          [
            (ge "${toString t.major}.${toString t.minor}.0-0")
            (lt (bumpMinor t.major t.minor))
          ]
        else
          [ (ge (versionOf t)) (lt (bumpMinor t.major t.minor)) ];

      # Plain comparators, `=`/no-op and x-ranges (`0.2`, `0.1.x`, `>=0.2`).
      expandXRange =
        op: t:
        let
          isEq = op == null || op == "=";
          isGt = op == ">";
          isLt = op == "<";
          isLe = op == "<=";
          isGe = op == ">=";
        in
        if t.major == null then
          if isGt || isLt then nullSet else [ ]
        else if !isEq && (t.minor == null || t.patch == null) then
          let
            xm = t.minor == null;
          in
          if isGt then
            [
              (ge (
                if xm then
                  "${toString (t.major + 1)}.0.0-0"
                else
                  "${toString t.major}.${toString (t.minor + 1)}.0-0"
              ))
            ]
          else if isLe then
            [ (lt (if xm then bumpMajor t.major else bumpMinor t.major t.minor)) ]
          else if isGe || isLt then
            [
              (cmp op "${toString t.major}.${toString (if xm then 0 else t.minor)}.0-0")
            ]
          else
            throw "dshVersionRange: unsupported range operator ${op} with a wildcard version"
        else if t.minor == null then
          [ (ge "${toString t.major}.0.0-0") (lt (bumpMajor t.major)) ]
        else if t.patch == null then
          [
            (ge "${toString t.major}.${toString t.minor}.0-0")
            (lt (bumpMinor t.major t.minor))
          ]
        else
          [ (cmp (if isEq then "=" else op) (versionOf t)) ];

      expandHyphen =
        from: to:
        let
          fromCmp =
            if from.major == null then
              [ ]
            else if from.minor == null then
              [ (ge "${toString from.major}.0.0-0") ]
            else if from.patch == null then
              [ (ge "${toString from.major}.${toString from.minor}.0-0") ]
            else if from.hasPre then
              [ (ge (versionOf from)) ]
            else
              [ (ge "${fullOf from}-0") ];
          toCmp =
            if to.major == null then
              [ ]
            else if to.minor == null then
              [ (lt (bumpMajor to.major)) ]
            else if to.patch == null then
              [ (lt (bumpMinor to.major to.minor)) ]
            else if to.hasPre then
              [ (cmp "<=" (versionOf to)) ]
            else
              [ (lt (bumpPatch to.major to.minor to.patch)) ];
        in
        fromCmp ++ toCmp;

      expandOne =
        op: target:
        let
          t = parseTargetChecked target;
          normalizedOp = if op == "~>" then "~" else op;
        in
        if normalizedOp == "^" then
          expandCaret t
        else if normalizedOp == "~" then
          expandTilde t
        else
          expandXRange normalizedOp t;

      operators = [ "~>" ">=" "<=" ">" "<" "=" "^" "~" ];

      splitOperator =
        token:
        let
          found = lib.findFirst (op: lib.hasPrefix op token) null operators;
        in
        if found == null then
          { op = null; target = token; }
        else
          {
            op = found;
            target = lib.removePrefix found token;
          };

      expandTokens =
        tokens:
        let
          go =
            acc: rest:
            if rest == [ ] then
              acc
            else
              let
                token = lib.head rest;
                tailTokens = lib.tail rest;
                parsed = splitOperator token;
              in
              if parsed.op != null && parsed.target == "" then
                if tailTokens == [ ] then
                  throw "dshVersionRange: operator ${builtins.toJSON token} has no version"
                else
                  go (acc ++ expandOne parsed.op (lib.head tailTokens)) (lib.tail tailTokens)
              else
                go (acc ++ expandOne parsed.op parsed.target) tailTokens;
        in
        go [ ] tokens;

      wordsOf =
        s:
        lib.filter (t: t != "") (
          lib.splitString " " (
            lib.replaceStrings [ "\n" "\t" "\r" ] [ " " " " " " ] (lib.trim s)
          )
        );

      altComparators =
        alt:
        let
          tokens = wordsOf alt;
        in
        if tokens == [ ] then
          null
        else if lib.length tokens == 3 && lib.elemAt tokens 1 == "-" then
          expandHyphen (parseTargetChecked (lib.head tokens)) (parseTargetChecked (lib.elemAt tokens 2))
        else
          expandTokens tokens;

      comparatorOk =
        version: c:
        let
          c0 = versionCompare version c.version;
        in
        if c.op == ">=" then
          c0 >= 0
        else if c.op == ">" then
          c0 > 0
        else if c.op == "<=" then
          c0 <= 0
        else if c.op == "<" then
          c0 < 0
        else
          c0 == 0;

      altOk =
        version: alt:
        let
          comparators = altComparators alt;
        in
        comparators == null || lib.all (comparatorOk version) comparators;
      evalRange =
        version: range:
        let
          trimmed = lib.trim range;
          # An empty alternative (`||`, trailing `||`) is semver's wildcard,
          # but an entirely empty range is rejected before reaching here.
          alternatives = lib.splitString "||" trimmed;
        in
        if
          trimmed == ""
          || lib.hasPrefix "workspace:" trimmed
          || lib.hasPrefix "file:" trimmed
          || lib.hasPrefix "link:" trimmed
          || lib.hasPrefix "http:" trimmed
          || lib.hasPrefix "https:" trimmed
        then
          false
        else
          lib.any (altOk version) alternatives;
    in
    version: range:
    let
      result = builtins.tryEval (evalRange version range);
    in
    result.success && result.value;

  # Derive a plugin's harness compatibility from its own package manifest,
  # mirroring dsh's admission rules. An explicit `engines.dsh` decides alone
  # (and ignores peers). Otherwise every `@deepseek-ai/dsh` or
  # `@deepseek-ai/dsh-*` peer dependency contributes a requirement; all must
  # admit the harness version because dsh publishes its core packages at one
  # shared version. The three source-workspace peer spellings (`workspace:^`,
  # `workspace:~`, `workspace:*`) always match the current runtime; other
  # empty or invalid ranges, including `workspace:` in `engines.dsh`, are
  # left as requirements and rejected by the range evaluator.
  dshPeerName = name: name == "@deepseek-ai/dsh" || lib.hasPrefix "@deepseek-ai/dsh-" name;

  workspacePeerRef = value: builtins.elem value [ "workspace:^" "workspace:~" "workspace:*" ];

  requirementsFromManifest =
    manifest:
    let
      enginesField = manifest.engines or { };
      engines =
        if builtins.isAttrs enginesField then
          enginesField
        else
          throw "requirementsFromManifest: manifest `engines` must be an object";
      hasDeclared = engines ? dsh;
      declared = engines.dsh or null;
      peersField = manifest.peerDependencies or { };
      peers =
        if builtins.isAttrs peersField then
          peersField
        else
          throw "requirementsFromManifest: manifest `peerDependencies` must be an object";
      peerRanges = lib.unique (
        lib.filter (r: r != null) (
          lib.mapAttrsToList (
            name: value:
            if !(builtins.isString value) then
              throw "requirementsFromManifest: manifest peerDependencies[${builtins.toJSON name}] must be a string"
            else if !(dshPeerName name) || workspacePeerRef value then
              null
            else
              value
          ) peers
        )
      );
    in
    if hasDeclared then
      {
        ranges =
          if builtins.isString declared then
            [ declared ]
          else
            throw "requirementsFromManifest: manifest `engines.dsh` must be a string";
        source = "engines.dsh";
      }
    else
      {
        ranges = peerRanges;
        source = if peerRanges != [ ] then "peerDependencies" else null;
      };

  # The requirement set for a plugin derivation, whether it was generated by
  # `mkDshPlugin` (which sets `dshRequirements`) or comes from a foreign
  # derivation that only carries the older single-range attribute.
  pluginDshRanges =
    plugin:
    let
      passthru = plugin.passthru or { };
      single = passthru.dshVersionRange or plugin.dshVersionRange or null;
    in
    passthru.dshVersionRanges or (if single == null then [ ] else [ single ]);

  pluginDshCompatible = version: plugin: lib.all (dshSatisfiesRange version) (pluginDshRanges plugin);
  # Newest release of a channel ("any", "stable", "rc", "beta", "alpha");
  # null when the channel has no release. Defined here rather than in the
  # returned attrset because `defaultRelease` needs it, and attributes in one
  # attrset cannot refer to each other.
  latestOf =
    channel:
    let
      candidates =
        if channel == "any" then
          releases
        else
          lib.filter (e: channelOf e.version == channel) releases;
    in
    if candidates == [ ] then
      null
    else
      lib.foldl' (acc: e: if versionCompare e.version acc.version > 0 then e else acc)
        (lib.head candidates)
        candidates;

  # TODO(release): switch to `latestOf "stable"` once dsh ships a stable
  # release. Every packaged entry is currently a pre-release, so the module's
  # default is honestly "the newest release candidate": a stable lookup is
  # null today, and a `latestOf "any"` fallback would only mean "some rc".
  defaultRelease = latestOf "rc";

  # A whole plugin set from declarations + the generated lock: the DRY form of
  # one `mkDshPlugin` call per plugin. `declarations` is an attrset or a path
  # to a file holding one; every hash comes from `pluginLock`, and a
  # `github` declaration additionally gets its rev + tree hash from there —
  # which is what makes "track the repo head" a regeneration instead of an
  # edit. Both defaults name this flake's own catalog; a downstream consumer
  # overrides them (see the README's mkDshPlugins section).
  mkDshPluginsFor =
    pkgs: args:
    # Plain `import`, not `callPackage`: dsh-plugins.nix returns an attrset of
    # plugins, and `callPackage` wraps the result in `makeOverridable`, which
    # injects `override`/`overrideDerivation` KEYS into it. A consumer doing
    # `lib.attrValues plugins` then feeds those functions to a `package`-typed
    # option and fails with “is not of type `package`”.
    import ../pkgs/dsh-plugins.nix (
      {
        inherit pkgs;
        declarations = import ../pkgs/dsh-plugin-catalog.nix;
        pluginLock = ../pkgs/plugins.lock.json;
      }
      // args
    );
in
{
  inherit releases versionCompare channelOf sanitizeVersion dshSatisfiesRange latestOf;
  inherit requirementsFromManifest pluginDshRanges pluginDshCompatible;
  inherit gitRelease defaultRelease srcCurlOpts;

  # The set form of `mkDshPlugin`: a declarations file (+ the generated lock)
  # in, `{ name = plugin; }` out. Takes `pkgs` explicitly because it sits at
  # flake-lib level, where no system is in scope.
  mkDshPlugins = { pkgs, ... }@args: mkDshPluginsFor pkgs (builtins.removeAttrs args [ "pkgs" ]);

  # One release entry (pkgs/versions.json) → one package set.
  mkDshPackageSet =
    pkgs: entry:
    let
      deepseek-harness = pkgs.callPackage ../pkgs/deepseek-harness.nix {
        inherit (entry) version srcHash pnpmDepsHash;
        commit = entry.commit or null;
        srcUrl = entry.srcUrl or null;
        nameSuffix = entry.nameSuffix or null;
        # The same string `scripts/prefetch-dsh-version.sh` hashes with, so
        # the pin it produces is the fetch this derivation performs.
        curlOpts = srcCurlOpts;
        # The harness itself gates its `pluginList`, so a bare
        # `.override { pluginList = …; }` — which bypasses `withPlugins` —
        # is checked too.
        rangeChecker = dshSatisfiesRange;
      };
    in
    {
      inherit (entry) version;
      unstable = entry.unstable or false;
      inherit deepseek-harness;
      dsh = deepseek-harness;
      # Static compatibility gate: every requirement derived from a plugin's
      # declaration/manifest must admit this set's harness version. Kept here
      # as well as in the harness so the failure names the package set (more
      # legible than a bare derivation error) and so this path stays explicit.
      withPlugins =
        pluginList:
        deepseek-harness.override {
          pluginList = map (
            plugin:
            let
              ranges = pluginDshRanges plugin;
            in
            if ranges == [ ] then
              plugin
            else
              assert lib.all (dshSatisfiesRange entry.version) ranges
                || throw "plugin ${plugin.pnpmName or plugin.pname or plugin.name} requires dsh ${lib.concatStringsSep " && " ranges}, but this package set is ${entry.version}";
              plugin
          ) pluginList;
        };
      mkDshPlugin = args: pkgs.callPackage ../pkgs/mkDshPlugin.nix args;
      # The set form, bound to this set's `pkgs`.
      mkDshPlugins = args: mkDshPluginsFor pkgs args;
    };
}
