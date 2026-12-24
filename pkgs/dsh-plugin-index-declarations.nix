# Turn the Discover format-1 plugin index published by
# WangYiBen0/dsh-plugin-index into plugin declarations.
#
# The index is the machine-generated manifest (written by that repository's
# `scripts/gen-plugin-index.py` and validated before publication): every entry
# carries its npm name, exact version, pinned Git source commit and optional
# package directory / engines.dsh range. Its npm names come from each accepted
# package's own `package.json` `name`, never from repository slugs. This
# adapter keeps the vendored snapshot as the single source for the default
# catalog instead of checking in a second generated Nix file.
{ index ? ./plugins.index.json }:

let
  data = builtins.fromJSON (builtins.readFile index);

  parseGithub =
    url:
    let
      match = builtins.match "https://github\\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)" url;
    in
    if match == null then
      throw "dsh-plugin-index: only canonical https://github.com/<owner>/<repo> sources are supported, got ${url}"
    else
      {
        owner = builtins.elemAt match 0;
        repo = builtins.elemAt match 1;
      };

  declarationOf =
    entry:
    let
      versions = entry.versions or [ ];
      version =
        if versions == [ ] then
          throw "dsh-plugin-index: ${entry.name or "<unnamed>"} has no versions"
        else
          builtins.head versions;
      source = version.source or (throw "dsh-plugin-index: ${entry.name} has no source");
      optionalRange =
        if (version.engines or { }) ? dsh then { dshVersionRange = version.engines.dsh; } else { };
      optionalPackageDir =
        if source ? path then { packageDir = source.path; } else { };
      parsed = if source.type == "git" then parseGithub source.url else { };
    in
    if source.type == "git" then
      {
        github = {
          inherit (parsed) owner repo;
          rev = source.commit;
        };
        version = version.version;
      }
      // optionalPackageDir
      // optionalRange
    else if source.type == "npm" then
      {
        npmName = entry.name;
        npmVersion = version.version;
        version = version.version;
      }
      // optionalRange
    else
      throw "dsh-plugin-index: ${entry.name} uses unsupported source type ${toString source.type}";
in
builtins.listToAttrs (
  map (entry: {
    name = entry.name;
    value = declarationOf entry;
  }) (data.plugins or [ ])
)
