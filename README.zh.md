<div align="center">

# DeepSeek Harnix

[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)（dsh）的 Nix 打包与声明式配置。

[English](README.md) | 中文

[![CI](https://github.com/WangYiBen0/deepseek-harnix/actions/workflows/ci.yml/badge.svg)](https://github.com/WangYiBen0/deepseek-harnix/actions/workflows/ci.yml)
[![Update dsh versions](https://github.com/WangYiBen0/deepseek-harnix/actions/workflows/update-versions.yml/badge.svg)](https://github.com/WangYiBen0/deepseek-harnix/actions/workflows/update-versions.yml)
[![Built with Nix](https://img.shields.io/badge/Built_With-Nix-5277C3.svg?logo=nixos&labelColor=73C3D5)](https://nixos.org)
[![platforms](https://img.shields.io/badge/platforms-x86__64--linux_%7C_aarch64--linux_%7C_aarch64--darwin-informational)](#平台)
[![powered by dsh](https://img.shields.io/badge/powered_by-dsh-4D6BFE?style=flat-square&logo=deepseek&logoColor=white)](https://github.com/deepseek-ai/deepseek-harness)

**每一个已打包的 dsh 发行版**都会成为一个包集合，**树外插件**
可从 npm 或任意源码树构建，**profile** 则以声明式方式管理。

</div>

- **每一个已打包的 dsh 发行版**都会成为
  `legacyPackages.<system>.dshPackageSets` 下的一个包集合，并提供
  `latest` / `latestRc` / `latestStable` / … 等 channel 快捷方式；其
  `deepseek-harness` 可用 `.override { pluginList = [ … ]; }` 覆盖，
- **`git`** 构建上游默认分支的固定头部（`pkgs/git.json`），
  因此总有一个比最新发行版更新的包集合，
- **`mkDshPlugin`** 可从 npm 包或任意源码树构建树外插件（"bundle"）——
  无需手动填写元数据；**`mkDshPlugins`** 可从一个声明文件构建整套插件
  （npm `latest`、GitHub 追踪或本地源码），版本与 hash 都冻结在生成的
  lock 文件里，
- **`pkgs/plugins.index.json`** 是扫描 GitHub topic `dsh-plugins` 生成的
  Discover format-1 索引快照，覆盖所有真正的 DSH 插件，由独立的目录仓库
  [`WangYiBen0/dsh-plugin-index`](https://github.com/WangYiBen0/dsh-plugin-index)
  发布；每个条目的 npm 名称取自其包的 `package.json` `name`，绝不是仓库
  slug。默认目录由它构建，并把每个条目暴露在
  `legacyPackages.<system>.dshPlugins.<scope>.<package>`（或无 scope 的
  `unscoped.<package>`）下，并由 GitHub Action 同步快照与 lock，
- **`pkgs/versions.json`** 是一份只追加的 hash 列表；GitHub Action 会自动
  追加新的上游 `dsh-v*` 发行版，
- **NixOS / Home Manager 模块**以声明式方式管理 dsh profile 及其插件列表，
  并可将 Web UI 作为 systemd 用户服务运行。

## 快速开始

```console
# 运行最新的已打包发行版
$ nix run .#dsh

# 某个 channel 的最新版——它们是真实存在的包，所以 `nix flake show` 能列出
$ nix build .#deepseek-harness-rc
$ nix build .#deepseek-harness-git      # upstream's default branch head

# 构建指定发行版。没有任何东西被预先实例化：只有在点名该版本时才会从
# 版本字符串生成包，因此 `packages` 不会随发行版列表增长。
$ nix build .#legacyPackages.x86_64-linux.dshPackageSets."0.2.1-rc.2".deepseek-harness

# 在 Nix 代码里可以跳过 attrset，直接调用生成器
$ nix eval --impure --raw --expr '((builtins.getFlake (toString ./.))
    .legacyPackages.x86_64-linux.dshPackage "0.2.1-rc.2").drvPath'

# 列出已打包的发行版与 channel。`nix flake show` 在这里帮不上忙：它只打印
# derivation，而 attribute set 套 attribute set 并不是 derivation。
$ nix eval .#legacyPackages.x86_64-linux.dshPackageSets --apply builtins.attrNames
[ "0.1.0-rc.7" "0.1.0-rc.8" … "0.2.1-rc.2" "0.2.1-rc.3"
  "latest" "latestAlpha" "latestRc" "git" ]
```

## 平台

| `systems` 条目 | 状态 |
| --- | --- |
| `x86_64-linux` | CI 会构建端到端插件检查、Home Manager 模块检查以及包测试 |
| `aarch64-linux` | CI 在原生 ARM runner 上构建同一组检查；不运行 NixOS VM 测试（托管的 ARM runner 没有 KVM） |
| `aarch64-darwin` | 每次 push 都在 CI 中求值（`nix flake check --all-systems`）；同样的包定义、同样的插件构建器，但既不构建也不运行任何东西——没有 macOS runner |

未列出 Intel Mac：当前 nixpkgs 已移除 `x86_64-darwin`，因此对该系统求值会在
这个 flake 的任何代码运行之前就中止。

代码树中有三处平台分支，其中只有前两处仅限 Linux：

- 运行时 wrapper 仅在 Linux 上把 `bubblewrap` 加入 `PATH`（macOS 没有
  namespace sandbox；wrapper 干脆不带它），
- `programs.dsh.services.web` 是 systemd 用户单元，因此在 Darwin 上是
  空操作，
- NixOS VM 测试与 registry tarball 检查（通过 import-from-derivation
  读取 tarball 元数据）只在其能运行的地方存在。

除此之外——包、profile、插件构建和 CLI——都与平台无关。

`dshPackageSets` 的键是精确的版本字符串加上 channel 快捷方式：
`latest`（总体最新）、`git`（固定的分支头部）以及 `latest<Channel>`——
`latestStable`、`latestRc`、`latestBeta`、`latestAlpha`——仅在对应 channel
有发行版时存在。channel 由 semver 的预发布标签推导。

Flake 输出：

| 输出 | 内容 |
| --- | --- |
| `packages.<system>.deepseek-harness` | 最新候选版（`latestRc`，也是 `default`）——dsh 尚无稳定发行版，见 `lib/default.nix` 中的 `TODO(release)`。没有按发行版划分的包，因此列表不会随发行版数量增长 |
| `packages.<system>.deepseek-harness-<channel>` | `-stable`、`-rc`、`-beta`、`-alpha`：每个有发行版的 channel 一个别名，与其版本是同一个 derivation |
| `packages.<system>.deepseek-harness-git` | 上游默认分支的固定头部（`pkgs/git.json`） |
| `apps.<system>.*` | `dsh`——无需安装即可运行 CLI；`update-plugin-lock`——重新生成插件 lock（见[预置插件](#预置插件)） |
| `packages.<system>.dsh-plugin-registry` | 由默认插件目录构建的静态 npm registry 树 |
| `legacyPackages.<system>.dshPackageSet` | 函数 `version -> package set`（仅限 Nix 代码；按需实例化一个发行版） |
| `legacyPackages.<system>.dshPackage` | 函数 `version -> deepseek-harness` derivation（仅限 Nix 代码） |
| `legacyPackages.<system>.dshPackageSets.<version>` | 每个发行版一个包集合，以精确版本字符串为键（每个条目是一个 thunk） |
| `legacyPackages.<system>.dshPackageSets.latest`, `.latestRc`, …, `.git` | channel 快捷方式（每个预发布标签的最新版，以及分支头部） |
| `legacyPackages.<system>.dshPlugins` | 默认插件目录：手工维护的夹具加内置的外部 topic 索引快照，由 `pkgs/plugins.lock.json` 固定，按 npm 名称嵌套——带 scope 的为 `dshPlugins.<scope>.<package>`，无 scope 的为 `dshPlugins.unscoped.<package>` |
| `lib.mkDshPluginFor.<system>`、`lib.mkDshPluginsFor.<system>` | 针对指定系统的插件构建器 / 插件集合构建器（纯求值可用）；`lib.mkDshPlugin` / `lib.mkDshPlugins` 是 impure 形式 |
| `overlays.default` | 将 `deepseek-harness`、`mkDshPlugin`、`mkDshPlugins` 和 `dshPackageSets`（仅按版本为键，没有 `latest`/`git` 快捷方式）注入 pkgs |
| `nixosModules.default`, `homeModules.default` | 声明式 profile 和服务 |
| `checks.<system>.*` | 最多十三个 check（Linux 额外包含 VM 与模块检查；registry tarball 检查仅限 x86_64-linux）；其中 `plugin-e2e`、`dsh-modules-vm`、`home-manager-module` 是关键（见「开发」） |

每个包集合都暴露 `deepseek-harness`（别名 `dsh`）、`withPlugins`、
`mkDshPlugin`、`mkDshPlugins` 和 `version`。

顶层只使用 flake schema 中的名称（`packages`、
`apps`、`checks`、`lib`、`legacyPackages`、`overlays`、`nixosModules`、
`homeModules`）：像 `dshPackageSets` 这样的自定义输出会让 `nix flake
check` 打印 `warning: unknown flake output …`，并让 `nix flake show` 将其
显示为 `unknown`，因此非 derivation 数据改为放在 `legacyPackages` 下。
Home Manager 的入口是 `homeModules`，上游 Nix 在它的 flake schema
（`src/nix/flake.cc`）中把 `homeModules` 列为已知输出——
`homeManagerModules` 是错误的名称。Lix 2.9x 仍早于该条目，会警告
`unknown flake output 'homeModules'`；警告无害，输出本身可用。另外要注意，
两种实现下 `nix flake show` 都会把函数型输出（`lib`、`homeModules`、
`overlays`）显示为 `unknown`。

## 预置插件

dsh 从两个锚点加载插件（"bundle"）：先是正在运行的安装，然后是活动 profile
的 `node_modules`。`pluginList` 把插件包符号链接进安装目录，因此
**每个 profile** 都能使用它们，无需运行包管理器，也无需网络访问：

```nix
# 为指定系统构建插件。flake 输出是纯求值，不能用 builtins.currentSystem，
# 所以系统必须写明；在 NixOS / Home Manager 里直接用 overlay 提供的
# pkgs.mkDshPlugin 即可。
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
      # 首次构建先留 `pnpmDepsHash = lib.fakeHash;`，
      # 报错里会打印真实的 "got:" hash，复制进来即可。
      pnpmDepsHash = "sha256-…";
    })
  ];
}
```

预置意味着**可解析**，而非已激活：激活是按 profile 的状态
（参见模块章节，或用 `dsh plugin` / Web UI 的插件管理器交互式激活）。

### DRY 之路：声明文件、lock、一条命令

手写版本号和 hash 撑不过一个插件。只声明**要什么**，让 lock 文件记录
**它解析到了什么**——hash 永远不由人手写：

```nix
# my-plugins.nix —— 三种声明形式：
{
  acme = {
    npmName = "@acme/dsh-plugin-acme";
    npmVersion = "latest";          # lock 会冻结具体版本
    # 可选：registry 声明中 npmName 默认是 "dsh-${key}"
  };
  whale = {
    github = "acme/dsh-plugin-whale";   # 或 { owner, repo, branch }：
  };                                    # 分支头部，由 lock 冻结
  tui = {
    github = "acme/dsh-tui";
    nestedPnpmDir = "vendor/dsh-std";   # 构建内部再装的嵌套 workspace；
  };                                    # lock 以 nestedPnpmDepsHash 钉住其 store
  local-thing.source = ./local-thing;   # 自己拥有的源码树；请附带 lockfile
}
```

解析或刷新 lock——npm 版本、GitHub 分支头、源码树 hash、依赖 store hash；
此后每次构建都完全离线：

```console
$ nix run github:WangYiBen0/deepseek-harnix#update-plugin-lock -- \
    --declarations ./my-plugins.nix --lock ./plugins.lock.json
```

变动不多时，重新生成是很便宜的：lock 会记录每个被追踪插件的 lockfile
字节与 fetcher 工具版本的指纹，只要指纹一致，已记录的依赖 store hash
就直接复用，不再触发任何构建——分支头动了但依赖没动的插件，几秒钟即可
重新钉住。`--jobs N`（默认 4）让确实需要的探测并行执行，`--only a,b`
把本次运行限制在指定插件上，`--refetch-dep-hashes` 则无视指纹、全部
重新推导。`--source-only` 只固定 Git 树并记录 manifest 快照（面向
topic 规模目录的第一遍快速扫描）；尚未推导出依赖 store hash 的条目会
带上 `depsPending`，它可以安全求值，并由后续的依赖阶段补齐。
`--max-seconds` 在时间预算用尽后停止调度新探测并写出部分 lock 的检查点，
`--transport curl` 则绕过 Nix daemon 直接下载归档。

再把整个集合变成 `pluginList`：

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

在 NixOS / Home Manager 里，overlay 把它缩短成
`pkgs.mkDshPlugins { declarations = ./my-plugins.nix; pluginLock = ./plugins.lock.json; }`。
重复运行是幂等的；`--check`（加 `--online` 可同时重新解析移动引用）会在
lock 与声明不再一致时失败。本仓库自己的目录也用同一套流程维护，只是多了
一个生成输入：`pkgs/plugins.index.json` 来自 GitHub topic 扫描，手工维护的
夹具留在 `pkgs/dsh-plugin-declarations.nix`，目录工作流每次运行都会重新
生成 `pkgs/plugins.lock.json`。

### `mkDshPlugin`

```nix
mkDshPlugin {
  # 二选一（只能给一个；源码树用 `source`）：
  source = fetchFromGitHub { … };       # 任意源码树 / fetcher 结果
  npmName = "@acme/dsh-plugin-acme";    # 或从 npm registry 拉取，给出一个版本
  npmVersion = "1.2.3";                 #   ——或 `"latest"`，由 `pluginLock`
  hash = "sha256-…";                    #   解析——以及 tarball 的 hash

  # DRY 写法：不给版本、不给 hash，只给一个生成的文件。
  pluginLock = ./plugins.lock.json;     # 由 `scripts/lock-dsh-plugins.py` 写出
  lockKey = "@acme/dsh-plugin-acme";    # 默认取 `npmName`

  # 可选：
  packageDir = "packages/plugin";       # workspace 成员（monorepo）
  pname = "…";                          # 覆盖从 package.json 探测到的
  version = "…";                        #   元数据
  pnpmDepsHash = lib.fakeHash;          # 依赖 store hash（pnpm 项目）
  npmDepsHash = lib.fakeHash;           # … 或 yarnDepsHash（yarn）
  npmLockfile = ./package-lock.json;    # 未自带 lockfile 的 tarball 用
  npmBuildScript = "build";             # 同时作为 pnpmBuildScript
  npmBuild = false;                     # 重新构建自带 lib/ 的 tarball
  npmRegistry = null;                   # 构建期的 registry 覆盖
  autoInstallPeers = null;              # null = 跟随 lockfile
  npmFlags = null;                      # 额外的 `npm ci` 参数
  dshVersionRange = ">=0.2.1-alpha.1 <0.3";  # 静态兼容性门禁
  nestedPnpmDeps = fetchPnpmDeps { … }; # 嵌套 workspace 的 pnpm store
  nestedPnpmDir = "vendor/dsh-std";     # … 以及指向它的位置
  pruneDevDependencies = false;         # 从输出中剔除 devDependencies
  env = { … };                          # 额外构建环境变量
  nativeBuildInputs = [ … ];
  meta = { … };
}
```

配合 `pluginLock` 时，`npmVersion = "latest"` 表示“lock 冻结的那个版本”：
调用处继续跟随 tag，而 `plugins.lock.json` 保存具体版本、tarball hash、
依赖 store hash，以及（当 tarball 本身不带 lockfile 时）解析出的
`package-lock.json`。显式参数仍然优先于 lock，因此一次性的固定无需改动 lock。

行为：

- 对于 GitHub 源码树，生成器会把包名/版本/描述以及 npm 平台约束记录在
  lock 中，因此求值整个目录无需 import-from-derivation；直接给出的源码树和
  tarball 仍会读取 `package.json`（一次很小的缓存读取），
- lockfile 决定使用哪个包管理器（pnpm / npm / yarn），全程离线构建；
  声明了依赖却未附带 lockfile 的插件会在构建期失败并给出说明，除非
  `pluginLock`（生成的条目）或 `npmLockfile` 提供了 lockfile，
- 输出是插件包目录（`package.json` 位于 `$out`）连同其 `node_modules`
  ——一个自包含的包，形状与 dsh 的 profile 加载器对树外 bundle 的期望一致。
  npm/yarn workspace 成员会在 `packageDir` 中运行构建脚本，并把提升到
  workspace 根目录的依赖合并进 `$out/node_modules`（pnpm 路径则使用
  `pnpm deploy --prod`），
- 一个 pnpm workspace 若还要构建带自己 lockfile 的**嵌套** workspace
  （`vendor/…`，一个 git submodule），需要它自己的依赖 store：
  解包 `nestedPnpmDeps`，并给 `nestedPnpmDir` 的 `pnpm-workspace.yaml`
  追加 `storeDir` + `offline`（pnpm 11 在这些设置上忽略 `.npmrc` 和
  `npm_config_*`）。声明式形式里只需写 `nestedPnpmDir`——生成器会探测
  该 store，并由 lock 以 `nestedPnpmDepsHash` 钉住，`dsh-plugins.nix`
  再在同一个含 submodule 的源码树上把它还原成 fetcher，
- `npmBuildScript` 为两种包管理器选择脚本；从 `build` 运行验证 harness
  的插件（dsh-tui）可将其指向 `compile`，
- peer（cordis 及其同类）**不会**自动安装（`autoInstallPeers =
  false`）：dsh 的运行时解析器会把安装中唯一的共享实例提供给每个 profile
  插件，因此插件绝不能打包第二份 cordis。

可通过 `lib.mkDshPluginFor.<system>` 访问，也可通过 `overlays.default`
作为 `pkgs.mkDshPlugin` 访问，或按包集合访问：
`legacyPackages.<system>.dshPackageSets.latest.mkDshPlugin`。不带系统前缀的
`lib.mkDshPlugin` 只在 impure 求值下可用（它读取 `builtins.currentSystem`）；
在纯 flake 求值中它会直接抛错，而不是猜一个系统。

### `mkDshPlugins`

集合形式包装了 `mkDshPlugin`：接受两个 DRY 参数（`declarations`、
`pluginLock`）以及任意 `mkDshPlugin` 参数——后者成为集合中每个条目的默认值。
声明映射以插件名为键，每个值是上面三种形式之一。`github` 条目通过
`pkgs.fetchFromGitHub` 从 lock 冻结的 `rev`/`hash` 解析——lock 里没有对应
条目（或已过期）时会抛出带重新生成命令的错误。当 GitHub 插件声明了依赖却
没有附带 lockfile 时，lock 生成器会用 npm 解析一份并记录在 lock 旁边
（效果等同于手动传入 `npmLockfile`）；若解析失败，该条目会记录在
`skipped` 中，下次重新生成时重试，而不会破坏目录中的其他插件。

可通过 `lib.mkDshPluginsFor.<system>` 访问，也可通过 `overlays.default`
作为 `pkgs.mkDshPlugins` 访问，或按包集合访问
（`legacyPackages.<system>.dshPackageSets.<v>.mkDshPlugins`）；不带系统前缀的
`lib.mkDshPlugins` 与 `mkDshPlugin` 一样受 `currentSystem` 限制。

## 声明式 profile（NixOS / Home Manager）

这些模块把 dsh profile 具体化为 store 构建的模板，并同步到
`<DSH_HOME>/profiles/<name>`，成为真实、可写的目录（包含 bundle 列表和插件
依赖的 manifest、用户 patch 层，以及 dsh 的 pnpm 设置）。dsh 每次启动都会
重写 profile 的根 include 文件，因此只读符号链接行不通。插件包从 store
符号链接进 profile 的 `node_modules`——dsh 把这类树外链接视为 linked root
——所以启动时**完全不涉及包管理器，也不涉及网络**。

```nix
# Home Manager——两行就是一个可用的 web profile
{ inputs, ... }:
{
  imports = [ inputs.deepseek-harnix.homeModules.default ];

  programs.dsh = {
    enable = true;
    profiles.web.template = "web";   # 随附的 web 模板，bundle 列表已内置
    services.web.enable = true;      # 生成 `dsh-web` systemd 用户单元
  };
}
```

这就是全部配置：`package` 默认为本 flake 自己的构建（带 shell 补全的那个），
`dshHome` 默认为 `~/.dsh`。

需要插件和 patch 层时，展开写是这样：

```nix
{ inputs, pkgs, ... }:
{
  imports = [ inputs.deepseek-harnix.homeModules.default ];

  programs.dsh = {
    enable = true;

    profiles.work = {
      # 也可以直接指定随附模板（`web`、`acp`、`headless`、`sdk`、
      # `sdk-minimal`）并完全略去 `bundles`——模板定义了整个列表，
      # 因此两者同时写会被拒绝。
      bundles = [ "@deepseek-ai/dsh-web-app" ];

      # 要安装并启用的插件，按 bundle 顺序。
      plugins = [
        (pkgs.mkDshPlugin { source = ./my-plugin; })
      ];
      # 只安装、不启用的插件（等价于插件列表里被禁用的一行）。
      disabledPlugins = [ ];

      # `cordis.patch.yml` 有两种归属方式，因为 dsh 会在运行时改写它：
      #
      #   `patches`     —— 配置。每次激活和每次重置都重写，命令式改动
      #                    无法保留。
      #   `seedPatches` —— 初始内容。仅在文件不存在时写入；之后的 reset
      #                    也会保留这份活文件。web UI 的模型选择器管理该
      #                    文件时用这个。
      seedPatches = [
        { id = "hmr"; disabled = true; }
      ];
    };

    services.web = {
      enable = true;
      profile = "work";
      host = "127.0.0.1";   # 必须是单个具体本地地址，通配地址会被拒绝
      port = 3080;
    };
  };
}
```

NixOS 用法相同（`nixosModules.default`），外加一个 `programs.dsh.users`
列表，用于指定哪些用户的 harness home 接收这些 profile（由系统激活脚本
同步，并 chown 给该用户）。

说明：

- `profiles.<name>.template` 原样采用某个随附模板的 bundle 列表
  （`web`、`acp`、`headless`、`sdk`、`sdk-minimal`）；不指定时，profile 以
  `@deepseek-ai/dsh-base` 开头（设置
  `profiles.<name>.includeBase = false` 可完全控制该列表），后接 `bundles`。
  随附列表供参考：web = `@deepseek-ai/dsh-web-app`, acp =
  `@deepseek-ai/dsh-acp-app`, headless = `@deepseek-ai/dsh-headless`, sdk =
  `@deepseek-ai/dsh-sdk-app`，
- `seedPatches` 与 `patches` 的区别：dsh 的 web UI、模型选择器和
  `dsh plugin` 会在运行时改写 `cordis.patch.yml`，因此 patch 层属于活状态
  的 profile 应使用 `seedPatches`（声明一次，之后归 dsh 所有），而非
  `patches`（声明本身，每次 reset 时重新应用）。激活与 `dsh-config-reset`
  都遵守这一点：seed 出的文件只会被创建，存在期间绝不会被覆盖。

### 激活只负责创建；`dsh-config-reset` 负责重新同步

`$DSH_HOME/profiles/<name>` 里有两类状态：**声明**（bundle 列表、插件、
patch 层，归 Nix 所有）与**运行时状态**（`cordis.yml`、会话、市场数据，
归 dsh 所有并在运行中改写）。因此“激活”和“重置”是两种不同的操作：

| | profile 不存在 | profile 已存在 |
|---|---|---|
| `nixos-rebuild switch` / `home-manager switch` | 按 store 模板创建 | **完全不动**；声明变了只打印一条提示 |
| `dsh-config-reset [名字…]` | 创建 | 按 store 模板覆盖声明；`cordis.yml` 等运行时状态保留，`seedPatches` 文件也保持 dsh 写入的内容 |

所以重新构建绝不会丢弃正在使用的 profile；要把改过的插件集合或 patch 层
推到已有 profile 上，需要显式执行：

```bash
dsh-config-reset            # 所有声明式 profile
dsh-config-reset web        # 只重置这一个
```

并非由该模块创建的目录（没有 `.dsh-managed` 标记）不会被激活触碰，只有在
reset 里点名时才会被接管。NixOS 上配置了多个 `programs.dsh.users` 时，
每个用户会得到各自的 `dsh-config-reset-<user>`，而不是一个会去猜的命令。

## 插件目录与 registry 订阅

默认目录有两个来源。`pkgs/plugins.index.json` 是扫描 GitHub topic
`dsh-plugins` 生成的 Discover format-1 索引快照，覆盖所有真正的 DSH
bundle，由独立的目录仓库
[`WangYiBen0/dsh-plugin-index`](https://github.com/WangYiBen0/dsh-plugin-index)
发布；`pkgs/dsh-plugin-declarations.nix` 保存手工维护的夹具和本地新增项。
特别地，条目的 npm 名称取自被接受包自己的 `package.json` `name`——绝不
来自仓库 slug、owner 或目录名。`pkgs/dsh-plugin-index-declarations.nix`
把索引转换成固定 Git 声明，`pkgs/dsh-plugin-catalog.nix` 合并两者，
`scripts/lock-dsh-plugins.py` 再把每个条目冻结进 `pkgs/plugins.lock.json`。
flake 将结果暴露在 `legacyPackages.<system>` 下的 `dshPlugins`，按 npm
scope/package 嵌套：带 scope 的名称为 `dshPlugins.<scope>.<package>`，
无 scope 的为 `dshPlugins.unscoped.<package>`，没有压平的 slug 或 hash
后缀。它还会构建 `dsh-plugin-registry`——一个**静态 npm registry 树**，
dsh 的插件管理器可从中安装（按照 `--registry` 的处理方式，dsh 的 registry
就是 npm registry）：

```console
$ nix build .#legacyPackages.x86_64-linux.dshPlugins.unscoped.test-persona
$ nix build .#dsh-plugin-registry
$ cd result && python3 -m http.server 4873
# 然后在 dsh 的插件管理器里把 http://127.0.0.1:4873 设为 registry，
# 或者：pnpm --registry http://127.0.0.1:4873 add <plugin>
```

每个包都会获得一份 npm 元数据文档（`index.json`，包含
`dist.tarball`/`shasum`/`integrity`）和一个 tarball；`catalog.json`
汇总该列表。`registryBaseUrl` 可覆盖：
`dsh-plugin-registry.override { registryBaseUrl = "https://plugins.example.com"; }`。

### 生成的 topic 索引

索引的生成与 Discover format-1 校验位于独立的
[`WangYiBen0/dsh-plugin-index`](https://github.com/WangYiBen0/dsh-plugin-index)
仓库。该仓库里的 `scripts/gen-plugin-index.py` 扫描 topic，跟进 workspace
声明和 monorepo 包目录，只输出默认分支中确实包含真正 bundle 的仓库：非
private 的 `package.json`、合法的 npm 名称和精确 SemVer 版本、非空的
`dsh.bundle.patch` 路径或列表，以及包内存在且不止包含注释的 patch 文件。
挂着 topic 的非插件、private workspace 外壳、非法 `engines.dsh` 范围、
重复 npm 名称，以及使用 SHA-256 commit id 的仓库（Discover format 1 要求
40 位十六进制 commit）都会被过滤掉。每个保留条目都固定到验证其 manifest
与 patch 文件时所用的确切 commit；它的 npm `name` 读取自被接受包自己的
`package.json` `name`，绝不从仓库 slug、owner 或包目录推导。同一仓库的
独立校验器 `scripts/check-plugin-index.py` 在发布前验证结果。

flake 将发布出来的 `plugins.index.json` 作为 `pkgs/plugins.index.json`
内置；更新工作流（`.github/workflows/update-plugins.yml`）每天以及手动
触发时运行，拉取最新的已校验快照，依次运行源码 lock 阶段与带预算的依赖
阶段，并创建 pull request；auto-merge 会等 CI 通过后再启用。本仓库不再
包含扫描器或 format-1 校验器——只有内置快照和声明适配器。

目录拆分后，插件只声明一次，也只固定一次：

| 文件 | 内容 | 由谁写 |
| --- | --- | --- |
| `pkgs/plugins.index.json` | 内置的 Discover format-1 topic 索引快照：npm 名称、精确版本、固定 Git commit、包路径和 `engines.dsh` | `WangYiBen0/dsh-plugin-index`（由 action 同步） |
| `pkgs/dsh-plugin-index-declarations.nix` | 从索引到固定 `github` 声明的适配器 | 你 |
| `pkgs/dsh-plugin-declarations.nix` | 手工维护插件**是什么**：`npmName`、它跟随的 tag（`"latest"`）、源码树、`dshVersionRange` | 你 |
| `pkgs/dsh-plugin-catalog.nix` | 合并后的声明表（夹具 + 生成索引） | 你 |
| `pkgs/plugins.lock.json` | **哪一份字节**：解析后的版本、tarball/树 hash、manifest 快照、依赖 store hash、解析出的 `package-lock.json`，以及 `depsPending`、`skipped` 条目 | `scripts/lock-dsh-plugins.py` |

```console
# 从 WangYiBen0/dsh-plugin-index 刷新快照，然后固定目录：
$ curl -fsSL https://raw.githubusercontent.com/WangYiBen0/dsh-plugin-index/main/plugins.index.json \
    -o pkgs/plugins.index.json
$ ./scripts/lock-dsh-plugins.py           # 修改目录后重新生成
$ ./scripts/lock-dsh-plugins.py --check   # 结构性漂移，无网络
$ ./scripts/lock-dsh-plugins.py --check --online   # 同时重新解析移动引用
```

因此一条声明既不含 hash，也不含（registry 插件的）版本。升级插件是一行
改动加一次重新生成；当某条声明没有 lock 条目、lock 里带着声明已不存在的
键，或条目缺少版本时，`plugin-lock` check 会失败——而对比记录的 tarball
hash 与 npm 上实际值的，是 `--check --online`，因为 Nix 的 check 本身无法
重新抓取。

真正的插件仍可能无法离线打包（npm 解析不了依赖树、临时抓取失败、仓库没有
可用的 lockfile）。生成器会把这类情况记录在 `skipped` 中，而不是中止整个
目录；`dsh-plugins.nix` 会把它们排除在可构建集合之外，下次运行再重试。
`skipped` 标记仍必须指向真实声明，且不能与已固定条目重叠——`plugin-lock`
check 会同时检查这两点。

因此目录工作流分两遍锁定：`--source-only` 先为每棵新增或移动的源码树
写入 rev、hash 和 manifest，然后依赖阶段在时间预算内补齐 store hash。停留在
`depsPending` 状态的条目仍然可以求值，也仍属于 `dshPlugins` 下的
`legacyPackages.<system>.dshPlugins.<scope>.<package>`（或
`unscoped.<package>`）；
只有在其 hash 补齐前构建它才会失败——源码树已带 lockfile 时给出 Nix
标准的 `got:` hash，依赖阶段尚未生成 lockfile 时则给出缺少 lockfile 的
说明。下次运行会复用已完成的条目，从预算停止处继续。

### 静态版本范围

目录条目（以及任何 `mkDshPlugin` 调用）都可携带静态的 harness 要求。
声明可以设置 `dshVersionRange`，同时也会从插件自己的包 manifest 推导
要求：显式的 `engines.dsh` 单独决定（peer 被忽略）；否则每个
`@deepseek-ai/dsh` 或 `@deepseek-ai/dsh-*` `peerDependencies` 范围各贡献
一条要求（三种 workspace peer 写法 `workspace:^`、`workspace:~` 和
`workspace:*` 总是满足，与 dsh 运行时准入一致）。每条要求——所有推导出的
peer 范围以及任何声明范围——都必须接受 harness 版本。
例如，一个 peer 范围只覆盖 `0.2.x` 系列的插件不接受 `0.3.0-rc.4`，因此
求值会在构建开始前拒绝它。

只要插件遇到 harness 版本，flake 就会**在求值时**强制执行这道门禁：

- `dshPackageSets.<v>.withPlugins [ … ]` 在任一要求不接受该集合的版本时
  求值失败，
- `.deepseek-harness.override { pluginList = …; }` 同样会失败——包本身会
  检查它的 `pluginList`，所以绕过 `withPlugins` 并不能绕过门禁，
- NixOS 模块会断言、profile derivation 会失败：当某个 profile 插件有不
  接受 `programs.dsh.package` 的要求时。（Home Manager 没有
  `assertions` 选项，因此那把门禁由 profile derivation 承担。）

支持的语法：以空白分隔的 `>= > <= < =` 比较符、`^`、
`~`/`~>`、`||` 备选、`x`/`X`/`*` 通配符和部分版本
（`0.2`、`0.1.x`），以及 `a - b` 连字符范围；语义与 node-semver 的
`includePrerelease: true` 准入一致，预发布版本按 SemVer 比较，`*` 也接受
预发布版本。空、格式错误或不支持的范围都视为不满足（fail closed），与
`semver.satisfies` 一致。示例：
`dshVersionRange = ">=0.2.1-alpha.1 <0.3";`。

## Shell 补全

dsh 本身不带补全支持（commander 也没有），因此该包会把脚本安装到标准路径——
`share/bash-completion/completions/dsh`,
`share/zsh/site-functions/_dsh`, `share/fish/vendor_completions.d/dsh.fish`。
它们补全启动器参数、profile 名称（运行时从 `$DSH_HOME/profiles` 读取，并与
随附的模板名称合并），以及 `--from-default-profile` 的模板。

`dsh plugin` 没有被重新实现：它把参数转发给 pnpm，所以脚本也把参数转发给
pnpm 自己的 `completion-server`。于是 pnpm 的命令列表、每个命令的参数列表
（包括 `add` 的 `--save-dev`）以及感知 workspace 的补全，都跟随随 dsh 安装的
那个 pnpm，而不是一份冻在 shell 脚本里的清单。dsh 自己处理的部分——
`--profile`、`-h`，以及 `allow-version` / `revoke-version` /
`version-exemptions` 这三个动词——与它们并列补全。

把该包放入 `environment.systemPackages` / `home.packages` 后，
bash-completion、zsh 和 fish 会自动识别它们。

## Web UI 作为 systemd 用户服务

`programs.dsh.services.web.enable` 会安装一个 `dsh-web` systemd **用户**
服务，运行 `dsh --profile <profile> --no-open`（默认 profile 为 `web`）：

```nix
# NixOS——该单元通过 ConditionUser 限定到所配置的用户。
programs.dsh = {
  enable = true;
  users = [ "alice" ];
  services.web.enable = true;
  services.web.profile = "work";       # a managed or shipped profile
  services.web.extraArgs = [ "--verbose" ];
};

# 无需登录即可在开机时启动：
users.users.alice.linger = true;
```

```nix
# Home Manager——该单元属于执行激活的用户。
programs.dsh.services.web.enable = true;
```

用 `systemctl --user {start,stop,status} dsh-web` 管理；日志通过
`journalctl --user -u dsh-web` 查看。

## 发行版跟踪（hash 列表）

`pkgs/versions.json` 为每个已打包的发行版保存一条记录：

```json
{ "version": "0.2.1-rc.2", "rev": "dsh-v0.2.1-rc.2",
  "srcHash": "sha256-…", "pnpmDepsHash": "sha256-…" }
```

[`.github/workflows/update-versions.yml`](.github/workflows/update-versions.yml)
每天运行：它会列出上游 `dsh-v*` 标签，并对列表中缺失的每个版本，用
[`scripts/prefetch-dsh-version.sh`](scripts/prefetch-dsh-version.sh) 计算源码
和 pnpm 依赖的 hash（标准的两次遍历 fake-hash 技巧，针对该 flake 锁定的
nixpkgs），然后开一个 pull request 追加这些条目，并开启自动合并，让它在 CI
通过后自行合入（`main` 要求 pull request 及其检查，因此不再有直接推送的路径）。默认的
`packages.*.deepseek-harness` 始终是**最后**一条。

该列表覆盖**每一个**历史上的上游标签，因此旧发行版仍然可构建、可寻址——
例如
`nix build .#legacyPackages.x86_64-linux.dshPackageSets."0.1.5-rc.3".deepseek-harness`。请注意，
打包逻辑（`pkgs/deepseek-harness.nix`）是针对当前 dsh 维护的：
标签越旧，其构建越可能需要打包方面的工作，即使它的 hash 能正常解析。

手动添加发行版：

```console
$ ./scripts/prefetch-dsh-version.sh 0.2.1-rc.2 > new.jsonl
$ python3 scripts/merge-versions.py pkgs/versions.json new.jsonl
```

同一个 workflow 也会维护 `pkgs/git.json`。该文件是单个*移动*的固定点，
而不是列表：

```json
{ "branch": "master", "version": "0.2.1-rc.3",
  "commit": "22ddee3…", "srcHash": "sha256-…", "pnpmDepsHash": "sha256-…" }
```

它记录上游默认分支的头部（是 `master`，不是 `main`），
`dshPackageSets.git` 构建的正是该 commit——所以它比最新发行版更新，
又不是漂移不定的目标。手动刷新：

```console
$ ./scripts/prefetch-dsh-version.sh --git > git.json
$ python3 scripts/merge-git.py pkgs/git.json git.json
```

它的 `version` 保持上游自己的字符串（分支头部通常仍带着上个发行版的
版本号），因此 `dsh --version` 和打包的版本测试依然如实；derivation 名称
会加上 `-git-<shortrev>` 后缀，以便区分两次构建。

## 开发

Input 被固定到 `github:owner/repo` ref 加上记录在 flake.lock 中的
`narHash`/`rev`——绝不固定到会变的 `archive/*.tar.gz` URL，其 hash 会在上游
变化并破坏每一次求值。用 `nix flake update` 升级。

这是一个由 git 跟踪的 flake，因此它的输入是 Git **跟踪**的文件。对已跟踪
文件的未提交改动**会被**纳入——进入一份 `-dirty` 副本，Nix 会给出提示
（`warning: Git tree … is dirty`）；而**未跟踪**的文件根本不会被复制进去。
这种不对称在两个方向上都值得注意：脏工作树会静默改变你实际构建的东西，
而从没 `git add` 过的新文件对 Nix 等于不存在。构建前先 `git add`，发布用
一次干净的 commit。

```console
$ nix build .#checks.x86_64-linux.plugin-e2e   # 端到端：dsh + Nix 构建的
                                               # 插件 + 声明式 profile
$ nix flake check --all-systems                # 本机执行全部 check，
                                               # 其余系统只求值
```

值得了解的 check：

| Check | 证明什么 |
| --- | --- |
| `plugin-e2e` | 一个由 Nix 构建、经 `pluginList` 预置的插件，通过声明式 profile 挂载，并在真实 `dsh` 中让 patch 层生效 |
| `dsh-modules-vm` | 真实 NixOS VM：`$HOME` 展开、seed 的 patch 层在重建后保留、`dsh-config-reset` 语义，以及针对假模型端点的一次真实 agent 回合 |
| `home-manager-module` | 生成的激活脚本与 systemd 单元 |
| `mkDshPlugin-npm`、`mkDshPlugin-npm-workspace`、`mkDshPlugin-pnpm-workspace`、`mkDshPlugin-npm-registry` | 四条打包路径（npm lockfile、npm workspace 成员、pnpm workspace 成员、registry tarball） |
| `plugin-index` | 内置的外部索引快照可按 format 1 解析并映射到声明表 |
| `plugin-lock` | `pluginLock` 能解析 `npmVersion = "latest"`、仓库 lock 覆盖每一条声明（`skipped` 除外）、skipped 标记指向真实声明、未固定的插件是求值错误 |
| `range-eval` | `dshVersionRange` 的算术，以及不兼容插件会被拒绝 |
| `plugin-registry`、`git-pin`、`versions-json` | registry 树、移动的 `git` 固定点、发行版列表 |

`test/minimal-plugin/` 是端到端检查使用的仅含 patch 的 bundle 夹具：
它通过 `mkDshPlugin` 构建，用 `pluginList` 预置进 harness，通过声明式
具体化的 profile 挂载，而该检查会验证其 patch 层在运行中的 dsh 里生效。

## 插件固定与依赖锁定

插件在调用处固定，并且绝不手写 hash。选哪种形式，取决于你想自己拥有多少：

| 对象 | 固定方式 |
| --- | --- |
| 全部，一个生成文件里 | `pluginLock = ./plugins.lock.json` + `npmVersion = "latest"` ——见 [`scripts/lock-dsh-plugins.py`](scripts/lock-dsh-plugins.py) |
| 产物 | registry tarball（`npmName` + `npmVersion`）或源码树（`source`）的 `hash` |
| 依赖树 | **你**自己的 lockfile：`npmLockfile = ./package-lock.json`，或 `pnpm-lock.yaml` 覆盖该插件的 `source` 树加上 `pnpmDepsHash` |
| ABI | `dshVersionRange`，在求值时对照 harness 版本检查 |

lock 这条路是 DRY 的那条，也是本仓库自己的目录在用的：声明只写包名和 tag，
生成器负责解析版本、tarball hash、依赖 store hash，并在已发布的 tarball
或 GitHub 树声明了依赖却不带 lockfile 时，在 lock 旁边解析出一份
`package-lock.json`。GitHub 条目还会记录解析后的 manifest 快照，因此在外
系统上求值整个目录时不需要 import-from-derivation。每次升级只需重新生成
一次，不必从构建日志里抄 digest，而一旦两者漂移，`plugin-lock` 就会让 CI
失败。

`package.json` 中的范围仍具有它们一贯的含义，但无法在构建*内部*解析：
Nix 构建没有网络，因此 npm/pnpm 将不得不针对一个不可达的 registry 去解析
`^1.2.3`，而且结果无论如何都得计算 hash。因此该范围只在**你**重新生成
lock 时起作用，而沙箱消费的是 lock——不是范围。自带 lockfile 或完全没有
运行时依赖的插件不需要任何额外处理。

有两个陷阱值得记住，因为两者都是静默的：

- 参数名是 `pluginLock`，不是 `lock`。nixpkgs 自带一个 `pkgs.lock`，
  `callPackage` 会把它注入任何同名参数——正是当初把 nixpkgs 的 `src`
  （一个 throw 别名）和 `commit`（`commit-4.x` 编辑器）塞进 harness
  derivation 的那个坑。
- `npmVersion = "latest"` 需要 lock 才能解析；没有 lock 时这是求值错误，
  而不是去构建 tag 今天所指向的东西。

要对已发布插件做本地兼容性运行，用例是位于被 git 忽略的 `.prefetch/` 下的
临时文件：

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

构建器的已知限制（与任何夹具无关）：

- 从**源码**构建的插件会针对其 peer（`@deepseek-ai/*`、
  cordis）编译；`mkDshPlugin` 不会把 dsh 安装注入
  `node_modules`，因此只要存在已发布的 tarball 就优先使用它，
- `build` 脚本运行的 harness 需要活的 dsh（`verify:build`）的插件，
  必须把 `npmBuildScript` 指向一个纯编译脚本。

## 仓库布局

结构类似 nixvim：精简的 `flake.nix`（flake-parts），输出接线在
`flake-modules/`，内部辅助函数在 `lib/`，包构建器在 `pkgs/`，
NixOS/HM 模块在 `modules/`。索引生成与 Discover format-1 校验位于独立的
[`WangYiBen0/dsh-plugin-index`](https://github.com/WangYiBen0/dsh-plugin-index)
仓库；本仓库内置它发布的快照，并负责 lock 与构建器。

| 路径 | 用途 |
| --- | --- |
| `flake.nix` | input + `flake-parts.lib.mkFlake`，别无其他 |
| `flake-modules/` | 输出接线：`packages.nix`（packages、apps、包集合）、`overlays.nix`、`checks.nix`、`modules.nix`（NixOS/HM 模块、`lib.mkDshPlugin`）、`lib.nix`（把 `lib/` 暴露为模块参数） |
| `lib/default.nix` | 内部辅助函数：发行版列表、版本名清理、`mkDshPackageSet`、静态要求/范围求值 |
| `pkgs/deepseek-harness.nix` | deepseek-harness 包（版本 + hash 参数化） |
| `pkgs/mkDshPlugin.nix` | npm/GitHub → dsh 插件包构建器 |
| `pkgs/plugins.index.json` | 由 `WangYiBen0/dsh-plugin-index` 发布的 Discover format-1 快照（由 action 同步） |
| `pkgs/dsh-plugin-index-declarations.nix` | 索引 → 固定 `github` 声明的适配器 |
| `pkgs/dsh-plugin-declarations.nix` | 手工维护的夹具和本地目录新增项（插件是什么，不含 hash） |
| `pkgs/dsh-plugin-catalog.nix` | 合并后的默认目录：内置索引 + 手工声明 |
| `pkgs/plugins.lock.json`、`pkgs/plugin-locks/` | 目录的生成固定点（版本、hash、manifest、解析出的依赖树） |
| `scripts/lock-dsh-plugins.py` | 重新生成插件 lock |
| `test/plugins/driver.sh` | 真实插件兼容性运行的通用驱动器（用例位于 `.prefetch/`，从不提交） |
| `test/vm-modules.nix` | `checks.<system>.dsh-modules-vm` 背后的 NixOS VM 测试 |
| `test/minimal-plugin/`、`test/npm-plugin/`、`test/npm-workspace-plugin/`、`test/workspace-plugin/`、`test/peer-plugin/` | 四条 `mkDshPlugin` 打包路径以及 manifest 推导要求的夹具 |
| `pkgs/dsh-plugin-registry.nix`、`pkgs/dsh-registry-writer.js` | 默认目录的静态 npm registry 树 |
| `pkgs/completions/` | bash/zsh/fish 脚本，以及驱动各 shell 的检查 |
| `pkgs/versions.json` | 发行版 hash 列表（只追加，由 action 维护） |
| `pkgs/git.json` | `dshPackageSets.git` 的移动固定点（由 action 维护） |
| `modules/options.nix` | 共享的 `programs.dsh` 选项 |
| `modules/nixos.nix` | NixOS 模块（激活同步、用户服务） |
| `modules/home-manager.nix` | Home Manager 模块（激活同步、用户服务） |
| `modules/dsh-profile.nix` | profile 目录模板 derivation 构建器 |
| `modules/dsh-profile-writer.js` | 写入 profile 的 `package.json`、`cordis.patch.yml` 和 `pnpm-workspace.yaml` |
| `modules/profile-range-assertions.nix` | NixOS 模块的 `dshVersionRange` 断言 |
| `modules/profile-sync.nix` | store 模板 → 可写 profile 目录同步 |
| `scripts/prefetch-dsh-version.sh` | 单个发行版的 hash 计算（`--git` 取分支头部） |
| `scripts/merge-versions.py` | versions.json 合并辅助脚本 |
| `scripts/merge-git.py` | 原地刷新 `git` 固定点 |
| `.github/workflows/update-plugins.yml` | 每日从 `WangYiBen0/dsh-plugin-index` 拉取快照、刷新 lock 并创建 pull request（由 action 维护） |
