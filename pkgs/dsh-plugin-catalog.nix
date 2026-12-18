# The default plugin catalog: hand-maintained declarations (the test fixtures
# and any local additions) plus every genuine plugin from the generated
# Discover index under pkgs/plugins.index.json.
#
# The index-to-declaration adapter is pure data: hashes never live here.
# scripts/lock-dsh-plugins.py freezes every repository commit, tree hash and
# dependency-store hash into pkgs/plugins.lock.json.
let
  manual = import ./dsh-plugin-declarations.nix;
  indexed = import ./dsh-plugin-index-declarations.nix { };
  collisions = builtins.filter (name: builtins.hasAttr name manual) (builtins.attrNames indexed);
in
if collisions != [ ] then
  throw "dsh-plugin-catalog: declarations and plugins.index.json both define ${builtins.concatStringsSep ", " collisions}"
else
  manual // indexed
