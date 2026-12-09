# 第 16 章 Web 服务端与客户端：host / api / client

> 对应代码：[`packages/host`](../packages/host/)（10 个包）· [`packages/api`](../packages/api/)（10 个包）· [`packages/client`](../packages/client/)（86 个包）· [`apps/web`](../apps/web/)
> 官方参考：[`docs/subsystems/web-client.zh.md`](../docs/subsystems/web-client.zh.md) · [`web-server.zh.md`](../docs/subsystems/web-server.zh.md) · [`typert.zh.md`](../docs/subsystems/typert.zh.md)（700 行）· [`slots.zh.md`](../docs/subsystems/slots.zh.md) · [`conversation.zh.md`](../docs/subsystems/conversation.zh.md) · [`packages/client/AGENTS.md`](../packages/client/AGENTS.md)

## 本章目标

前 15 章都在讲 Host 侧。本章讲**浏览器那一半怎么被装起来、怎么和 Host 说话**。读完你能回答：

1. 三个组各自的边界在哪？为什么 `api` 要单独存在？
2. `window.__DSH_BOOT__` 是什么？为什么里面的 `<` 要被转义？
3. "lazy-CJS" 模型是什么意思？为什么插件 bundle 注册时**不执行**？
4. 为什么**静默就表示私有一份**？baseline externals 为什么"隐形"？
5. `provides` 为什么只允许 `immediately` 层的包用，而且**只有 `ui-react` 在用**？
6. 页面遇到"Host 换了 release"为什么不加载新代码、只提示重载？
7. 哪些配置会同步到浏览器？为什么**别人的页面拿到的是另一套值**？
8. `--host 0.0.0.0` 为什么不支持？请求信任检查防的是什么、**不防什么**？
9. Gateway 为什么"**从不提供默认 Peer**"？上行和下行为什么信任级别不同？
10. 客户端的"三层红线"是什么？为什么"业务数据住在对象层，永不放进 store"？

---

## 16.1 三个组的边界

| 组 | 角色 | 例子 |
|---|---|---|
| [`host`](../packages/host/) | **服务端**：HTTP 服务器、SPA 静态服务、目录选择、在应用内打开、插件清单 | `ctx.webServer` |
| [`api`](../packages/api/) | **Remote 层**：把 Host 的业务能力暴露成类型化方法调用 | `ctx.remote.session` |
| [`client`](../packages/client/) | **浏览器端**：连接、模块加载、UI 插件 | `ctx.connection` / `ctx.modules` |

[`host/README.md:12`](../packages/host/README.md#L12) 把边界说得很清楚：

> These packages are **product packages**; the browser **transport** lives in [`client/`](../packages/client/README.md), and the composed application is [`apps/cli`](../apps/cli/README.md) booting the [`dsh-base` bundle](../packages/bundle/base/cordis.patch.yml) that **serves the web app under `apps/web/`**.

而 [`api/README.md:12`](../packages/api/README.md#L12)：

> The `api/` group provides the application's **Remote layer**: a Client environment can call the business capabilities running on the Host... as **typed method calls**, receive results or streams, send **uplink items on an open stream**, and **observe forwarded Host events**. ... **streaming session data is deliberately outside it**.

最后半句很关键：**会话数据流不走 Remote 层**（那是另一条通道）。

---

## 16.2 启动注入：`window.__DSH_BOOT__`

[`client/modules/README.md:81`](../packages/client/modules/README.md#L81)：

> The wire between them is **the boot graph** — `WebBootEntry` rows injected as **`window.__DSH_BOOT__`**, **with `<` escaped so plugin-controlled strings cannot break out of the script element**. The vendored Loader's only consumption point is `EntryTree.import`, so **the module system is the single replacement for "how plugin code arrives"**.

三个要点：

**① boot graph 是 Host→浏览器的启动清单。** 每个客户端插件的行都在里面。

**② `<` 被转义。** 因为这张表直接写进一个 `<script>` 元素里，而里面的字符串**由插件控制**（包名、配置值）。不转义的话，一个名字里带 `</script>` 的包就能**跳出脚本元素注入任意 HTML**。这是一条很具体的 XSS 防御。

**③ `EntryTree.import` 是唯一的接入点。** 也就是说——**Cordis Loader 里"插件代码怎么来"这件事被整个替换成了模块系统**。这正是第 2 章那条"不存在特权内核"的体现：连"代码怎么加载"都是可替换的。

### 声明的形状

[`modules/README.md:34`](../packages/client/modules/README.md#L34)：

> A browser plugin package declares `dsh.client` in its `package.json` with **`platform: 'web'`**, exports a **`./client`** bundle, and lists any non-baseline module requests under **`dsh.client.external`**. The host half turns each declaration into **a served bundle under `/plugins`**, **ordered so dynamic providers load before their consumers**.

---

## 16.3 lazy-CJS：注册 ≠ 执行

[`modules/README.md:85`](../packages/client/modules/README.md#L85)：

> **Executing a plugin bundle registers its factory and optional `meta` without calling them.** First import or synchronous require **materializes** JavaScript and caches its exports; **recursive require cycles reject**.

```
bundle 脚本执行  →  注册 factory（不调用）
第一次 import / require  →  真正 materialize
```

**"注册"和"执行"分开**是整套设计的基础——它让"页面启动时只知道有哪些插件"成为可能，而不必启动时就把所有插件代码跑一遍。

### combo：一次请求加载多行

[`modules/README.md:43`](../packages/client/modules/README.md#L43)：

> The application **combo scripts** carry only each plugin's `client.js` entry and register those factories once during boot; **module bodies remain lazy and run only at first import or materialization**.

而失败处理写得非常具体：

> **A combo whose `<script>` fails to load is requested once more**; a combo that loads **without registering a row is never re-executed**, because **the batch script registers its packages in sequence and a replay would stop at the first duplicate registration**. In both cases each still-missing row then loads **its own one-resource combo URL**, so **one failed batch costs at most three requests per missing row** and leaves the rows it did register untouched.

三种情况：

| 情况 | 处理 | 理由 |
|---|---|---|
| combo 脚本加载失败 | **再请求一次** | 可能是瞬时网络问题 |
| 加载成功但没注册某行 | **不重跑** | 批脚本按序注册，重跑会在第一个重复注册处停住 |
| 仍然缺的行 | 各自加载**单资源 combo** | 最终兜底 |

**"一次失败批量最多花 3 个请求/行"** —— 这是一个算过账的失败预算。

而失败诊断（[`modules/README.md:43`](../packages/client/modules/README.md#L43)）：

> The module system records **the last import failure per row** (transport, registration, dependency cascade, or factory execution); **the Web boot audit reports that text per entry**. A transport failure's text **names each failed attempt once, in the order the attempts first occurred**, and ends a repeated attempt with its count, such as `(2 attempts)`.

**四类失败分开记录，而且重复尝试会带上次数。** 这是"诊断要说人话"的一个实例。

### 共享模块：静默即私有

[`packages/client/AGENTS.md`](../packages/client/AGENTS.md)：

> **Silence means a private copy.** Third-party implementation libraries outside the baseline may be bundled independently. A value reached only through `import type` is erased and creates no request.

而 baseline（[`AGENTS.md`](../packages/client/AGENTS.md)）：

> The client baseline is centralized in [`web/src/platform.ts`](web/src/platform.ts): `PLATFORM_MODULES` lists the specifiers **every dynamic bundle leaves to the module table by default**: Cordis, Zod, and the static Client library `client/store`, which the shell seeds; React, React DOM, and TanStack Virtual, which the `immediately` row `ui-react` provides; and `ui-slots`, `ui-primitives`, and `ui-dockkit`.
>
> **Baseline externals are implicit for every dynamic bundle.** **Do not repeat entries from `PLATFORM_MODULES` in `dsh.client.external`.**

**默认共享，不写就共享**（baseline 部分）；**没在 baseline 里的，不写就各带一份**（第三方库）。

这套规则的价值在于：**同一份 React 实例必须共享**（否则 hooks 会炸），所以 React 是 baseline；而一个日期库各包各带一份并无害处，所以默认私有。**规则的选择依据是"共享是否有害"**。

而且 `dsh.client.external` 有一条明确的定位（[`AGENTS.md`](../packages/client/AGENTS.md)）：

> **`dsh.client.external` is not a feature-plugin dependency mechanism.** Infrastructure, transport, or generated assembly may add a package-specific non-baseline value request... **a feature plugin may request only rows under `packages/api/`**.

**功能插件不能借 `external` 去拿另一个功能插件的值** —— 跨包行为只能走 Cordis 服务或 slots。

### `provides`：只给第一层用

[`modules/README.md:90`](../packages/client/modules/README.md#L90)：

> The registration of a package entry may carry `provides`: module ids, each mapped to a function... **A consumer requires a provided id synchronously and names no supplier, so only a package of the stage-one (`immediately`) tier, whose script runs before any other bundle is imported, may provide.**
>
> ... **`ui-react` is the only package that provides**.

**为什么必须是第一层？** 因为**消费者是同步 require 它，而且不说明供给者是谁**——所以供给者必须保证在任何消费者之前就已经注册好了。只有 stage-one 层的脚本满足这个条件。

注册被拒绝的情形（[`modules/README.md:92`](../packages/client/modules/README.md#L92)）：

> Registration rejects, naming the package, a `provides` field on **a chunk registration**, on a registration whose package is **not a row of the current boot graph**, and on a row that is **not `immediately`**. It also rejects a provided id that already names **a registered module, a boot graph row, or another package's provided id**, and **a later registration under a provided id**. **A rejected registration registers nothing.**

**"被拒的注册什么都不注册"** —— 失败是全或无的（第 11 章 lsp 的"全或无"是同一个取向）。

---

## 16.4 配置怎么到浏览器

### 只有 volatile 字段过去

[`modules/README.md:52`](../packages/client/modules/README.md#L52)：

> A plugin's **top-level `.volatile()` Config fields** reach its browser face. The package puts its Config interface in `src/types.ts` for both faces and **keeps the only Schemastery schema on its Host face**; **ordinary fields and every `role('secret')` position, including positions inside a volatile object, dictionary, or array, stay on the Host**.

| 字段类型 | 到浏览器？ |
|---|---|
| `.volatile()` 顶层字段 | ✅ |
| 普通字段 | ❌ |
| `role('secret')` 位置（**任何嵌套深度**） | ❌ |

**秘密字段的排除是深度递归的** —— 一个 volatile 对象里嵌的 secret 也不会过去。这呼应第 9 章 credentials 的设计（"只传引用、不传值"）。

### 别人的页面拿到的是另一套值

这一段我认为是全章最需要留意的（[`modules/README.md:52`](../packages/client/modules/README.md#L52)）：

> **Only the owner's page receives the configured values; every other Peer, such as a LiveShare viewer, receives in the boot graph and in every plugin-events frame the values each plugin's schema resolves from an empty Config, and a row whose schema rejects an empty Config carries no values there.**

| 谁 | 拿到什么 |
|---|---|
| **属主页面** | 真实配置值 |
| **其它 Peer**（比如 LiveShare 观看者） | **schema 从空 Config 解析出来的值** |

**为什么？** 因为配置里可能有敏感信息（路径、端点、内部开关）。**把自己的配置发给所有观看者是不对的。** 所以"别人"拿到的是"默认值"——而**如果某个插件的 schema 不接受空 Config（也就是没有合理默认），那就一个值都不给它**。

**"schema 不接受空 Config 就不发"** 是一个很好的兜底：它把"能不能安全地展示默认值"这件事交给插件自己的 schema 决定。

### 浏览器侧的读法

> The browser face exports **no `Config`**; its `apply(ctx, config: SyncedConfig<Config>)` receives one **`SyncedConfigRef`** per field... `config.field.get()` reads the current frozen value **at operation time**. A component reads it through a hook: the plugin injects the reference in a slot `inject` `hooks` compartment... and the component calls `useFontSize(value => value)`. **Every field may read `undefined`, so the plugin handles the absent value at each read**; a secret field is one case, as the Host never sends it.

三条：

1. **浏览器面不导出 `Config`** —— 它拿到的是"同步引用"，不是一份拷贝。
2. **每个字段都可能读到 `undefined`** —— 插件必须在每次读的时候处理缺失（secret 字段是一个典型情形）。
3. **变更时逐字段比较 JSON，全部设置完才通知订阅者，且插件从不重挂**（[`modules/README.md:54`](../packages/client/modules/README.md#L54)）。

而一条硬规则：

> A Client face that **exports its own `Config` schema** keeps ordinary Cordis configuration and **fails to activate when its row also carries synced values**.

**两种配置机制不能混** —— 混了就激活失败。

---

## 16.5 release 身份：页面不会跨版本混跑

[`modules/README.md:59`](../packages/client/modules/README.md#L59)：

> Every graph carries the Host release identity as `release`: **this package's `version`, which releases share with the CLI, and the source `commit`** that the client build fixes into the built Host artifact. **Two releases are equal only when both fields are.**
>
> A page **applies graphs and rebuilt frames only while the connected Host serves the release the page booted from**, so **every module the page runs belongs to that release**; when the Host returns to it, the usual revision comparison replaces exactly the changed modules. **While the Host serves another release, the page applies nothing from it, keeps its current plugins running**, and publishes `ctx.modules.entries.releaseChange`... **only a page reload loads the other release**.

三个设计点：

**① `version` + `commit` 两个字段都相等才算同一个 release。** 因为同一个版本号可能来自不同的源码状态（开发构建）。

**② 跨 release 时不应用任何东西。** 页面继续跑**自己 boot 时那个 release 的插件**——**一个页面里的模块永远属于同一个 release**，不会出现"一半新代码一半旧代码"。

**③ 只能靠重载换 release。** 而且 `dismissRelease()` 只记住**最后一个**被忽略的 release（[`modules/README.md:59`](../packages/client/modules/README.md#L59)："it remembers only the last dismissed release, in page memory"）。

还有一条实用说明：

> **Retrying failed plugins on the Plugins page does not load the other release either**: the retry requests the boot release's artifacts, **which a Host serving another release no longer has**, so **it ends in a download failure**.

**因为 Host 已经不提供旧 release 的产物了** —— 所以"重试失败的插件"在跨 release 场景下必然失败。**这个行为被明确写出来，而不是留给用户猜。**

---

## 16.6 `webServer`：绑定地址与请求信任

### 未指定地址在加载时就拒绝

[`host/webserver/README.md:38`](../packages/host/webserver/README.md#L38)：

> `host` takes **one concrete IPv4 or IPv6 literal of a local interface**... **An unspecified address — including the IPv4-mapped forms Linux reads as IPv4 any — is rejected at load instead of opening the port on every interface at once.**

所以 **`dsh web --host 0.0.0.0` 是不支持的**（[`client/connection/README.md:48`](../packages/client/connection/README.md#L48) 明确写了）。

**为什么？** 因为"在监听时才发现自己暴露到了所有网卡"太晚了。**在配置加载时就拒绝**（fail loud）比"运行后给警告"可靠。

而地址分类有几个很细的辅助：

- `isLoopbackHost(host)` / `isWildcardHost(host)` —— **按解析后的值分类**，所以"映射写法或带 zone 的写法"会被归类为它真正指向的地址。
- `normalizeBindAddress(host)` —— 返回准备好当 URL host 的文本。
- **一个很漂亮的例子**（[`:38`](../packages/host/webserver/README.md#L38)）：

> **`::0.0.0.1` is loopback `::1` while `::127.0.0.1` is the non-loopback `::7f00:1`**

IPv6 尾部点分四段**命名的是该地址自己的低 32 位**，不是"IPv4 那台机器"。**这两个写法看起来像"本机"，实际一个是一个不是**——这段注释就是在防这个误解。

### 请求信任：防的是什么、不防什么

[`client/connection/README.md:48`](../packages/client/connection/README.md#L48) 这段是本章安全部分的核心：

> For matched `anonymous` and `required` WebServer routes, Connection applies `src/api-request-trust.ts` **before any credential verification**. `Host` must be **loopback, equal the listener's bind IP literal on any port, or match `trustedHosts`**... An attached HTTP(S) `Origin` **must name the same authority**, parsing Host under that Origin's scheme **to support HTTPS proxies over HTTP upstreams**; **`sec-fetch-site: cross-site` is refused**. Malformed configured authorities fail plugin load. ... **These checks defend DNS rebinding and cross-site requests, not identity.** Rejected sources receive **403** even on anonymous assets or login routes; **trusted unauthenticated** requests to protected routes receive **401**.

四个要点：

| 要点 | 内容 |
|---|---|
| 时机 | **在任何凭据校验之前** |
| 判据 | Host 是 loopback / 等于绑定 IP / 在 `trustedHosts` 里；Origin authority 一致；拒绝 `cross-site` |
| **防什么** | **DNS rebinding 和跨站请求** |
| **不防什么** | **不验证身份** |

**"defend DNS rebinding and cross-site requests, not identity"** —— 这句话极其重要。**DNS rebinding 的攻击面**是：恶意网页让你的浏览器把某个域名解析到 `127.0.0.1`，然后它就"同源"地访问了你的本地服务。**`Host` 检查就是防这个的**（因为那种攻击里 `Host` 会是攻击者的域名而不是 loopback）。

而"不验证身份"意味着：**403 是"来源不可信"，401 是"身份缺失"** —— 两个不同的失败，两个不同的码。

还有一条兼容性设计：

> Host and configured entries use **the listener's scheme for WHATWG default-port normalization, not forwarded headers or Origin**.

**不用 forwarded headers** —— 因为那是攻击者可控制的输入。而解析 Host 时用 **Origin 的 scheme** 是为了支持"HTTPS 代理转发到 HTTP 上游"这种部署。

### 认证与 Peer

[`client/connection/README.md:44`](../packages/client/connection/README.md#L44)：

> Every Host RPC method and WebSocket stream **requires an authenticated Peer**. ... Connection supplies centralized source and credential decisions through synchronous **`webserver/authorize`**; **WebServer enforces each matched route's `auth` and passes the selected Peer directly.**

两个细节：

- **`frontend-static` 声明"索引页需要认证、静态资源匿名"**（[`:48`](../packages/client/connection/README.md#L48)）——静态资源（JS/CSS）不需要凭据，但入口页需要。
- **HTTPS 和 HTTP 的 cookie 不互通**（[`:44`](../packages/client/connection/README.md#L44)）："HTTPS cookie names and signed audiences include the `https:` scheme, so **HTTP cookies cannot authenticate to a TLS listener even on the same hostname and port**"。

### 路由：命名即不相交

[`host/webserver/README.md:28`](../packages/host/webserver/README.md#L28)：

> **registration order carries no request-facing semantics because named routes compose to be disjoint.**

**注册顺序无关** —— 因为路由是**互不相交的命名路由**，不是"先匹配先赢"的中间件链。这消除了一整类配置顺序问题。

---

## 16.7 `api`：Remote 层

### 六个控制器

[`api/README.md:25-35`](../packages/api/README.md#L25-L35)：

| 包 | 角色 | `ctx` 键 |
|---|---|---|
| [`remotes`](../packages/api/remotes/) | **决定哪些 Host 能力与事件对 Client 可见** | —— |
| [`gateway`](../packages/api/gateway/) | 承载类型化一元调用、多路复用流（含 Client 上行）、转发 Host 事件 | `ctx.typertGateway` / `ctx.remote` |
| [`remote-access`](../packages/api/remote-access/) | **决定非属主 Peer 可以调哪些方法**，过滤列表结果 | `ctx.remoteAccess` |
| [`session-controller`](../packages/api/session-controller/) | 会话命令、历史流、实时控制状态、Agent/Session 身份策略 | `ctx.sessionController` |
| [`settings-controller`](../packages/api/settings-controller/) | 配置面的读写 | `ctx.settingsController` |
| [`workspace-controller`](../packages/api/workspace-controller/) | Workspace 变更与投影 | `ctx.workspaceController` |

**注意 `remotes` 和 `remote-access` 是两件事**：

| | 决定 |
|---|---|
| `remotes` | **暴露什么**（能力清单） |
| `remote-access` | **谁能调**（权限决定） |

### Gateway 的两条硬约束

[`api/gateway/README.md:33`](../packages/api/gateway/README.md#L33)：

> **Every call names the Peer it speaks for**: `InvokeRemoteRequest.peer` and the `peer` argument of `wireStream.open()` are **required**, and **the Gateway never supplies a default Peer**. Dispatch from a disposed Peer fails with `gateway/peer-disposed`, for unary calls, streams, `$events`, and `$events/result` alike, and **wire paths check it before they read the payload**.

**"从不提供默认 Peer"** —— 因为"默认身份"就是一类隐式授权。要求每次显式指名，就没有"忘了传就用了某个身份"的可能。而且**检查在读载荷之前**。

第二条是权限决定的位置（[`:33`](../packages/api/gateway/README.md#L33)）：

> For a call whose **Peer principal is not the owner**, after that validation and **before lookup and Context resolution**, the Gateway resolves the resources the call touches and asks **`ctx.remoteAccess.decide({ principal, action, resources, args })`** with the endpoint as the action... a refused call throws `remote-access/denied` with details `{ action, reason }`, so **a refused call fails before it activates any Session**. **An owner call is dispatched without resource resolution or a decision.**

**顺序**：参数校验 → **资源解析** → **权限决定** → lookup / Context 解析 → 真正调用。

**"被拒的调用在激活任何 Session 之前就失败"** —— 顺序选择的意义：**副作用发生在权限检查之后。**

而**属主调用跳过整个资源解析和决定** —— 因为属主本来就有权限，不必付这个成本。

### 上行与下行的信任不对称

这是本章我认为最值得记的一条（[`:45`](../packages/api/gateway/README.md#L45)）：

> **Uplink items are validated one by one at the Host because they arrive from the browser; downlink items are values the Host method produced and pass through unchecked.**

| 方向 | 来源 | 处理 |
|---|---|---|
| **上行**（Client → Host） | **不可信** | **逐项校验** |
| **下行**（Host → Client） | Host 自己产生的值 | 不检查 |

**这是把"信任边界在哪"编码进代码。** 呼应在 [`AGENTS.md`](../AGENTS.md#conventions) 那条：

> Trust TypeScript at typed same-process boundaries... **validate at parser/config, queued, model/tool JSON, durable/file, worker, process, and wire boundaries.**

**浏览器就是 wire 边界**，所以校验。

而且这条校验**发生在流上而不是连接上**：

> Each logical stream buffers at most `streamInboxBytes` (262144 by default) of uplink frame bytes; overflow fails the stream with `gateway/uplink-overflow`, and **an item after `end` fails it with `gateway/protocol`, in both cases without closing the socket**.

**失败的是这一条流，不是整个 socket** —— 一条坏流不该影响同一连接上的其它流。

### 心跳与"什么算活跃"

[`:41`](../packages/api/gateway/README.md#L41) 有一段很细的活性判定：

> The Host sends Ping control frames at the configured `websocketHeartbeatIntervalMs` interval (two seconds by default), and the browser answers Pong at the WebSocket protocol layer, so **idle network intermediaries see traffic without any Remote stream frame**.
>
> A Pong, any received frame, or **a downlink write that does not complete at once** counts as peer activity; with the default `'deflate'`, **a frame whose JSON text reaches the compression threshold is deflated asynchronously, so its completion always counts**. **A socket with no activity across two Ping intervals is terminated, so a congested link that delays the Pong behind data stays connected.**

三条：

1. **Ping/Pong 在协议层**，所以空闲连接也有流量（中间的代理不会因为"看起来空闲"而掐掉它）。
2. **"下行写入没有立即完成"也算活跃** —— 因为那说明对面在收数据。
3. **连续两个 Ping 间隔无活动才终止** —— 所以"拥堵但还活着"的连接不会被误杀。

**这是把"死连接"和"慢连接"分开的判定。**

### Gateway 与 `appReady` 的时序

[`:43`](../packages/api/gateway/README.md#L43)：

> When the launcher supplies `ctx.appReady`, Gateway **registers the WebSocket upgrade route only after successful application startup**. **Earlier connection attempts remain carrier failures handled by Connection's retry policy**, so **a restarting Host cannot accept streams while its controllers are still initializing**.

**重启中的 Host 不会在控制器还没就绪时接受流** —— 因为它**还没注册那条升级路由**。这是"用注册时机表达就绪"，而不是"先接受再检查状态"。

---

## 16.8 `connection`：传输代际与重连

### 代际（generation）

Remote mux socket 的每一次物理连接是一个 **generation**。规则（[`gateway/README.md:66`](../packages/api/gateway/README.md#L66)）：

> `ctx.remote.$stream()` returns a **single-consumer `RemoteStream` spanning physical carrier generations**. For answering Clients it permits **one immediate retry after an isolated stream failure while the carrier remains available**; after the Remote mux WebSocket is lost or replaced, or while no Host generation is available, **it reopens only on a connected generation newer than the lost one**.

**只在"更新的代际"上重开** —— 防止在同一个坏 socket 上反复重试。

### `RemoteResult<T>` 永不因载波问题 reject

[`gateway/README.md:62`](../packages/api/gateway/README.md#L62)：

> Every unary call resolves to **`RemoteResult<T>`** — `{ ok: true, value }` or `{ ok: false, error }` — and **never rejects for a carrier problem**: this face **folds an offline carrier into the error branch** and answers `gateway/cancelled` when the caller's signal aborts, **so no consumer wraps a call to recover one**.
>
> **Only an assembly fault still rejects**: wrong arity, an unmounted method, a withdrawn contribution, a missing Context adapter.

**两类失败分开**：

| 类型 | 表现 |
|---|---|
| **载波/业务失败**（离线、取消、Host 报错） | **返回值**（`ok: false`） |
| **装配错误**（参数个数不对、方法未挂载） | **reject** |

理由写得很直接：**"so no consumer wraps a call to recover one"** —— 如果载波问题会 reject，那每个调用点都得包一层 try/catch，而那是纯噪音。**所以把"可预期的失败"做成返回值，把"代码 bug"留成异常。**

配套的工具（[`:62`](../packages/api/gateway/README.md#L62)）：

> `isRemoteFailure(value)` is **the one predicate a consumer needs** — a caught value it accepts carries a Host code, and **anything it rejects is a local fault the caller should let crash**.

**"caller should let crash"** —— 本地 bug 就该炸，不要吞。

### `rpcId` 双向归属

[`packages/client/AGENTS.md`](../packages/client/AGENTS.md)：

> **rpcId is strictly bidirectional**: **the initiator mints, the responder echoes, and minting stays in Connection**.

**只有 Connection 能生成 rpcId，响应方只能回显。** 这样一条 rpcId 必然唯一归属一次发起，不会出现两个地方各造一个。

---

## 16.9 客户端的三层红线

[`packages/client/AGENTS.md`](../packages/client/AGENTS.md) 把架构写成三条单向知识线：

| 层 | 内容 | 约束 |
|---|---|---|
| **① 数据对象层**（React-free） | `client/connection` 拥有传输代际；`api/session-controller/client` 拥有 `ClientSessions → SessionManager → Session`；`client/store` 拥有快照引擎 | **纯对象，无 hook 成员** |
| **② 渲染机制层**（`ui-renderer` 等动态插件） | 所有 ctx→React 的接线：slot renderer、`SessionProvider`、uSES 适配 | **业务代码不依赖它的值** |
| **③ 展示组件层**（各插件的 `src/client/`，纯 props） | 消耗品，**预期被整体重写** | **业务逻辑不得渗入** |

两条不可谈判的规则（[`AGENTS.md`](../packages/client/AGENTS.md)）：

> - **Business data lives in the object layer, never a store.** Entry-declared stores carry **shared viewing/interaction state** (selection, drafts, panel widths); **sessions, frames, and connections stay in the object layer.**
> - **The web layer is pure presentation.** **Nothing that is only "how to draw" enters the session log.** Tool cards derive in the Client from raw call/result events and persisted result metadata; process-local control state uses its own snapshots and frames. **Unknown or malformed tool data falls back to the generic form.** A new **model-visible** input still requires a session event (repo-wide rule).

**第一条**把"持久/共享的业务数据"和"视图状态"分开：会话进对象层（因为它有生命周期和身份），面板宽度进 store（因为它只是查看状态）。

**第二条**是第 5 章那条"Model-visible ⟺ logged"的反向：**只有"怎么画"的东西不进日志**；而**新的模型可见输入仍然必须有会话事件**。而且"未知或畸形的工具数据回退到通用形态"——**客户端对坏数据是容错的，不是崩溃的。**

### 五个渲染数据通道与"数据访问阶梯"

`AGENTS.md` 的规定很具体：

| 通道 | 何时用 |
|---|---|
| owner props（在 `renderSlot` 处） | **父级已经知道** |
| 本地 state | **只有这个组件知道** |
| 声明的 store | **跨条目共享或跨重挂存活** |
| inject 回调 | 来自 apply 闭包的普通数据/回调 |
| 框架 hooks（标准座位） | 所有"渲染要读、且会在 React 之外变化"的东西 |

而**数据访问阶梯**（[`AGENTS.md`](../packages/client/AGENTS.md)）：

> resolve needs in this order: **framework hooks** (standing seats + provide/inject-bound `use<Name>`) → **a declared store** (`useStore`/`actions`) → **inject callbacks** → **anything else is a new framework extension point and needs main-thread arbitration**.

一条硬禁止：

> **Business components contain no subscription machinery** — no `useSyncExternalStore`, no manual subscribe wiring, no mirroring an external snapshot into local state or a second store.

**业务组件不许自己订阅。** 每个响应式事实必须归到它应有的通道上。这条规则的收益很实际：**订阅的数量和位置变成可审计的**，而不是散落在几百个组件里。

还有一条：

> **Effects do not synchronize state.** `useLayoutEffect` is not a default and `useEffect` is not the fix: **a layout measurement answers why it happens here, why CSS cannot express it, and why it must be pixel-based**, then takes an injected measurement hook.

**用 effect 同步状态被明确禁止** —— 要测量就得先回答三个"为什么"。

### 导出纪律

[`AGENTS.md`](../packages/client/AGENTS.md)：

> A UI plugin exports **no values beyond what cordis loading needs** — `apply` / `inject` (and `Config` where present), plus store factories consumed type-only... **Implementation components, pure helpers, constants, and store handles stay internal. Adding any new value export requires user sign-off, not a matching consumer.**

**"加一个新导出需要用户签字，而不是'有个消费者'。"** 这条把"公开面"的决定权上收了。

而跨包规则：

> A feature plugin **MUST NOT runtime-import or re-export another feature plugin's values**, and **MUST NOT declare `dsh.client.external` to obtain them**. Shared declarations use `import type`; **behavior crosses packages through injected Cordis services, and UI crosses packages through slots.**

**三种跨包方式各司其职**：类型用 `import type`、行为用 Cordis 服务、UI 用 slots。**没有第四条路。**

---

## 16.10 Slots 与 Conversation

### `children` = 声明 + 授权

[`packages/client/AGENTS.md`](../packages/client/AGENTS.md)：

> **children = declaration + authorization**: the slots your component renders are **exactly the keys of its registration's `children` object**... **Rendering an undeclared slot, or declaring one someone else declared, fails at load.** **Slot names mirror the composition path**: `<domain>.<entry>.<hole>` (for example, `'tool.call.toolview'`).

两条：

1. **能渲染哪些 slot = 你注册时声明了哪些。** 渲染未声明的 slot **在加载时就失败**。
2. **不能声明别人已经声明过的 slot。**（唯一例外是 shell 渲染 `'root'`。）

**slot 名字就是组合路径** —— 所以一个名字本身就说明了"它在哪个域的哪个条目的哪个洞"。

而注册进别人的 slot 有个专门的 API（[`AGENTS.md`](../packages/client/AGENTS.md)）：

> Use **`ctx.slots.inject(name, () => ctx.slots.register(...))`**; it **waits on the actual declaration**, **removes the contribution when that declaration collapses**, **reruns after redeclaration**, and **leaves with the caller's plugin fiber**.

**等真正的声明出现、声明塌了就把贡献摘掉、重新声明后重跑、随调用方 fiber 一起走** —— 这就是第 2 章 Cordis effect 生命周期那套东西在 UI 层的投影。**所以「注册进别人的 slot 不需要保证 apply 顺序」是被机制保证的，不是靠约定。**

### Conversation Node：热点路径不扫描

[`AGENTS.md`](../packages/client/AGENTS.md)（Conversation Node discipline）：

> A Chat business feature **registers one `ConversationNodeDefinition` and its keyed `conversation.chat.node` renderer**; **do not add its event switch or fold to `Session`, `SessionManager`, or a central built-in dispatcher**.
>
> `match(event)` reads **only the current `SessionEventLike`**... **packed rows are update-only**, and a Definition that consumes Assistant deltas **implements both scalar and `chunkrow/*` branches without expanding members**.
>
> **The append hot path and renderers never scan the full event window, Contexts, or Chat Nodes.**

三条：

1. **每个业务特性自己注册一个 node definition**，不加到中心分发器里 —— **又一个"扩展不改核心"**。
2. **`match` 只看当前事件** —— 所以它必须是 O(1) 的判别，不能回溯。
3. **热点路径和渲染器永不扫描完整事件窗口**（对应第 4 章那个"压缩流"设计：`chunkrow/*` 是**打包的行**，消费方**不展开成员**就能处理）。

**为什么"packed rows are update-only"？** 因为打包的行（第 4 章的 `AssistantStreamAccumulator` 记录）本来就是**增量**，它只能更新已有状态，不能独立产生一个新状态——这和"每个状态事件必须携带完整新状态"（第 13 章）是互补的两条：**一个是"谁带完整状态"，一个是"什么只能是增量"。**

---

## 16.11 构建与测试的阶梯

[`AGENTS.md`](../packages/client/AGENTS.md) 给了一条很实用的本地检查阶梯：

| 层级 | 命令 | 何时跑 |
|---|---|---|
| **1** | `pnpm run test:gui` | **每一处 GUI 改动**（秒级，无浏览器无服务器） |
| **2** | `DSH_SNAPSHOT=replay pnpm run test:web` | 任何可能改变**装配后浏览器产物或可见对话/UI 输出**的改动 |
| **3** | [dsh-pre-push-checks](../.agents/skills/dsh-pre-push-checks/SKILL.md) | 提 PR 前 |

第 1 条的评价很到位：**"This is the inner loop; run it as freely as a typecheck."**

而 `DSH_SNAPSHOT` 的三个模式分工（[`AGENTS.md`](../packages/client/AGENTS.md)）：`replay`（只读回放，Linux PR CI 也用这个）、`refresh`（**确认是有意的输出变化之后**才用）、`record`（需要 key，重新录制）。

一条诚实的补充：

> If `test:gui` is red on code you did not touch, **neither silently fix nor ignore it**: **note it in your handoff** so it lands in the next PR window's sweep.

---

## 16.12 扩展点与定制指引

| 你想做的事 | 怎么做 | 注意 |
|---|---|---|
| 加一个客户端 UI 插件 | 建 `packages/client/<name>` + 三处注册（见 checklist） | 缺任一处会**在不同阶段**失败 |
| 把 UI 放进某个位置 | `ctx.slots.register({ name, children, store, inject }, Component)` | **能渲染的 slot = 注册时声明的** |
| 注册进别人的 slot | `ctx.slots.inject(name, () => ...)` | **不依赖 apply 顺序** |
| 加一个 Chat 节点类型 | 注册 `ConversationNodeDefinition` + keyed renderer | 热点路径**不许扫描全窗口** |
| 让配置到浏览器 | 用顶层 `.volatile()` 字段 | **secret 位置永不去**；别人拿到的是空 Config 解析值 |
| 共享一个模块实例 | 确认它在 baseline 里，或**不写** `external` | 写错了会各带一份 |
| 给 Host 加一条 HTTP 路由 | 向 `ctx.webServer` 注册**命名路由** | 注册顺序**无语义** |
| 让一个能力对 Client 可见 | `remotes` 暴露 + `@Remote` 标记 | **暴露 ≠ 授权**，权限在 `remote-access` |
| 加一个流式方法 | `@Remote({ mode: 'stream' })` + `RemoteStream<Out, In>` | **上行逐项校验，下行不检查** |
| 收紧非属主访问 | `ctx.remoteAccess.decide(...)` | 属主调用**跳过**资源解析与决定 |
| 加一页 UI 文案 | 写进 typed locale 字典 | `verify-client-ui-i18n` 拒绝硬编码文案 |

---

## 16.13 本章自检

1. `host` / `api` / `client` 三组的边界各在哪？为什么 `api` 要独立出来？
2. `window.__DSH_BOOT__` 里的 `<` 为什么要转义？不转义会怎样？
3. "lazy-CJS"里"注册"和"执行"分别何时发生？为什么要分开？
4. 一个 combo 加载失败后，最多花几个请求去补？为什么"注册成功但缺行"不重跑？
5. baseline externals 为什么"隐式"？第三方库为什么默认私有？
6. `provides` 为什么只允许 `immediately` 层的包用？为什么 `ui-react` 是唯一的使用者？
7. 哪些配置会同步到浏览器？LiveShare 观看者拿到的是什么？为什么？
8. 一个 Client face 自己导出 `Config` schema 会怎样？
9. 两个 release 何时算相等？页面跨 release 时为什么不加载新代码？
10. `--host 0.0.0.0` 为什么不支持？
11. `::0.0.0.1` 和 `::127.0.0.1` 分别指向什么？
12. 请求信任检查防的是什么、**不防**什么？403 和 401 分别对应什么？
13. Gateway 为什么"从不提供默认 Peer"？
14. 非属主调用的检查顺序是什么？为什么"要在激活任何 Session 之前失败"？
15. 上行和下行为什么校验级别不同？
16. `RemoteResult<T>` 为什么把载波失败做成返回值而不是 reject？什么仍然 reject？
17. 客户端三层红线各是什么？"业务数据住对象层不放进 store"是在区分什么？
18. 为什么"业务组件不许自己订阅"？
19. `children = declaration + authorization` 意味着什么？渲染未声明的 slot 会怎样？
20. 为什么"packed rows are update-only"？它和第 13 章"状态事件必须带完整状态"是什么关系？

---

## 下一章

第 17 章讲**多形态交付**：`headless` / `sdk` / `acp` / `Desktop` / `Typert`。你会看到同一个会话内容如何被四种不同的载体交付（一次性运行器、JSON-RPC SDK、自动化专用 ACP、Electron 桌面），以及 Typert 这个"类型图"机制怎么让 Host 与 Client 共享同一套类型定义而不共享实现。
