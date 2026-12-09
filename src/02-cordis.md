# 第 2 章 Cordis 插件范式：Context / Service / Event / Effect

> 对应代码：[`vendor/cordis/src/`](../vendor/cordis/src/)（8 个文件，约 100 KB）
> 官方入门：[`docs/cordis-primer.zh.md`](../docs/cordis-primer.zh.md) · 动手教程：[`docs/cordis-tutorial/`](../docs/cordis-tutorial/index.zh.md)（7 篇）

## 本章目标

Cordis 是 DSH 全部行为的载体。读完本章你能回答：

1. `ctx.foo` 这行代码背后到底发生了什么？为什么它会**报错说 "without inject"**？
2. 为什么插件不需要手动编排启动顺序，也能保证依赖就绪？
3. `ctx.effect()` 返回的 disposer 在什么时机、以什么顺序执行？
4. waterfall 事件的 `next()` 为什么是一条硬性纪律（而不是风格建议）？
5. `isolate` 和 `intercept` 这两个作用域机制分别解决什么问题？
6. 写一个 DSH 插件时，什么该 default export、什么该 named export？为什么这条规则会导致过一个 P0 事故？

---

## 2.1 为什么 DSH 要 vendor 整个框架

[`vendor/README.md`](../vendor/README.md#L5) 第一段就说明了理由：

> They are copied into this monorepo instead of being depended on via npm, so that the harness **fully owns its framework layer** (auditable, patchable, pinned).

「完全拥有框架层」有三层含义，都体现在这个目录里：

| 含义 | 具体做法 |
|---|---|
| **可审计** | 上游版本与 commit 逐条记录在 manifest 表里。例如 `cordis` = `4.0.0-rc.12` @ `01b396240ce47cf2779c40af9bc445bb748fe112` |
| **可固定** | 不跟 npm 语义化版本走；升级是一次显式的 sync 操作 |
| **可打补丁** | 每一处与上游的分歧都必须登记在 "Local modifications" 里，分三类编号：**B**uild（打包集成，每次 sync 后机械重放）、**U**pstream（把上游未发布的 PR 提前合入）、**P**atch（本仓库拥有的行为改动） |

编号规则本身也说明了它的严肃程度（[`vendor/README.md`](../vendor/README.md)）：

> IDs are stable: remove an entry when its divergence no longer exists, **never renumber or reuse an ID**.

[`vendor/AGENTS.md`](../vendor/AGENTS.md) 的第一句就是警告：**不要随手改 `vendor/*/src/`**。

> 对你定制化开发的意义：Cordis 是**唯一**你几乎不应该改的一层。你的扩展应该写成新插件挂在它旁边 —— 这正是第 3 章要讲的 profile/bundle 机制存在的理由。

---

## 2.2 五个核心概念

[`docs/cordis-primer.zh.md:9-13`](../docs/cordis-primer.zh.md#L9-L13) 给出了规范的表述，我把它和后面的代码实现对应起来：

| 概念 | 原文 | 代码在哪 |
|---|---|---|
| **插件是实现 Service 的对象** | 可以是带可选 `inject` 和 `apply(ctx)` 的函数，也可以是 `Service` 子类 | [`registry.ts:92-133`](../vendor/cordis/src/registry.ts#L92-L133) |
| **上下文是服务的容器** | 一个服务占据一个稳定的 `ctx.<key>`；其他插件通过 key 查找服务，而非导入具体实现 | [`context.ts`](../vendor/cordis/src/context.ts) + [`reflect.ts`](../vendor/cordis/src/reflect.ts) |
| **通过 `inject` 声明服务依赖** | 插件声明所需服务后等待就绪才启动；加载顺序通过服务依赖表达 | [`registry.ts:71-89`](../vendor/cordis/src/registry.ts#L71-L89) + [`fiber.ts:625-668`](../vendor/cordis/src/fiber.ts#L625-L668) |
| **类型化事件用于通信** | 声明合并注册事件名，五种分发方式 | [`events.ts`](../vendor/cordis/src/events.ts) |
| **注册是可逆的副作用** | 通过 `ctx.effect()` / `ctx.on()` 安装，reload 和 teardown 时撤销 | [`fiber.ts:443-589`](../vendor/cordis/src/fiber.ts#L443-L589) |

> 第 5 条不是"最好这样"，而是 DSH 的硬性编码规范。见 [`AGENTS.md`](../AGENTS.md#conventions)：「**Registrations are effects**: every contribution goes through `ctx.effect()` / `ctx.on()`; a registry's `register()` returns the disposer」。

---

## 2.3 Context：一个 Proxy，不是普通对象

这是理解 Cordis 的地基。先看它的构造（[`context.ts:73-86`](../vendor/cordis/src/context.ts#L73-L86)）：

```ts
constructor() {
  this[symbols.isolate] = Object.create(null)
  this[symbols.intercept] = Object.create(null)
  const self = new Proxy<this>(this, ReflectService.handler)   // ← 关键这一行
  this[symbols.root] = self
  this.baseUrl = undefined
  this.fiber = new Fiber(self, {}, Object.create(null), null, () => [])
  this.reflect = new ReflectService(self)
  this.registry = new RegistryService(self)
  this.events = new EventsService(self)
  this.logger = new LoggerService(self)
  this.fiber._disposables.clear()
  return self                                                  // ← 构造函数返回 Proxy
}
```

**构造函数直接 `return` 一个 Proxy。** 所以你拿到的 `ctx` 永远不是那个原始对象，而是一个拦截了属性读写的代理。

### get 陷阱的三条路径

[`reflect.ts:188-217`](../vendor/cordis/src/reflect.ts#L188-L217) 是全书最重要的 30 行之一：

```ts
get: (target, prop, ctx: Context) => {
  if (isSpecialProperty(prop)) {                       // ← 路径 1：特殊属性直接放行
    return Reflect.get(target, prop, ctx)
  }
  if (Reflect.has(target, prop)) {                     // ← 路径 2：自身属性（含原型链）
    return getTraceable(ctx, Reflect.get(target, prop, ctx))
  }

  const error = createAccessError(`cannot get property "${prop}" without inject`)

  try {
    const def = target.reflect.props[prop]
    if (def?.type === 'accessor') {                    // ← 路径 3a：accessor
      return def.get.call(ctx, ctx[symbols.receiver], error)
    }

    const defSite = (ctx[symbols.shadow] as Context | undefined) ?? ctx
    if (!defSite.fiber.runtime) return ctx.reflect.get(prop, false)   // 无 fiber 的定义点：不检查
    return ctx.events.waterfall('internal/get', ctx, prop, error, () => {   // ← 路径 3b：服务解析
      const result = locate(defSite, prop)
      if (!result) throw error
      if (result.impl) return getTraceable(ctx, result.impl.value)
      error.message = `cannot get required service "${prop}" in inactive context`
      throw error
    })
  } catch (e: any) {
    throw e === error ? enhanceAccessError(e) : e
  }
},
```

`isSpecialProperty`（[`reflect.ts:97-102`](../vendor/cordis/src/reflect.ts#L97-L102)）放行四类：

```ts
function isSpecialProperty(prop: string | symbol): prop is symbol {
  return typeof prop === 'symbol'
    || RESERVED_WORDS.includes(prop)      // ['prototype', 'then']
    || parseInt(prop).toString() === prop  // '0', '1', '2', ...
    || prop.startsWith('_')                // 下划线开头视为私有
}
```

**这解开了两个常见的困惑**：

- 为什么往 `ctx` 上挂一个普通属性不会触发服务解析？因为它落在路径 1 或 2。
- 为什么约定 `_` 开头的字段（如 `fiber._disposables`）能直接访问？因为它们在路径 1 就被放行了。

### 那句 "without inject" 是什么

路径 3b 里，如果 `locate()` 找不到服务，抛出的就是那个占位 error，其 message 是：

```
cannot get property "tools" without inject
```

所以 **这条报错的含义是**：你在一个没有声明 `inject: ['tools']` 的插件里读了 `ctx.tools`。Cordis 不让你"顺手拿到"任何服务——**必须先声明依赖**。这就是 `inject` 机制在运行时的强制点。（对比：`ctx.get('tools')` 是**不检查 inject** 的读取，见 [`reflect.ts:280-282`](../vendor/cordis/src/reflect.ts#L280-L282)。DSH 对此有明确规定，见 §2.9。）

### locate()：向上游走的解析算法

[`reflect.ts:158-177`](../vendor/cordis/src/reflect.ts#L158-L177) 决定了"从我这个位置，能不能看到那个服务"：

```ts
export function locate(ctx: Context, name: string): { fiber?: Fiber; impl?: Impl } | undefined {
  const key = ctx[symbols.isolate][name]        // 目标隔离域的标签
  let table = ctx[symbols.isolate]
  let fiber = ctx.fiber
  while (true) {
    let impl: Impl | undefined
    for (const provision of fiber.provisions) {  // ① 当前 fiber 自己的提供
      if (provision.name === name && provision.ctx[symbols.isolate][name] === key) impl = provision
    }
    if (impl) return { impl }
    while (table !== fiber.ctx[symbols.isolate]) {   // ② 途中是否被另一个 isolate 截断
      if (!table || Object.hasOwn(table, name)) return
      table = Object.getPrototypeOf(table)
    }
    impl = fiber.committed?.[name]                   // ③ 上游 fiber 的已提交视图
    if (impl || name in fiber.inject) return { fiber, impl }
    if (!fiber.runtime) return                        // ④ 到根了
    fiber = fiber.parent.fiber
  }
}
```

**两个正交的维度**：

- **沿 fiber 链向上**（①③④）—— 子上下文能看见祖先提供的服务。
- **沿 isolate 表向上**（②）—— 一旦遇到某个祖先重新隔离了同名服务，**立即返回 undefined**，不再向上找。

第 ② 步的注释写得很好：`the walk reaches a context that isolates name again`。这就是 `isolate()` 能做到"不同实现互不干扰"的原因。

### 一个性能细节（对应 vendor 的 U3 条目）

注意 error 是**提前构造**的：

```ts
const error = createAccessError(`cannot get property "${prop}" without inject`)
```

而 `createAccessError`（[`reflect.ts:85-89`](../vendor/cordis/src/reflect.ts#L85-L89)）创建的是一个**没有栈**的占位对象：

```ts
// An access creates this placeholder before its outcome is known, since capturing a stack is costly.
function createAccessError(message: string): Error {
  const error = Object.create(Error.prototype)
  error.message = message
  return error
}
```

只有真的失败时，才用 `enhanceAccessError`（[`reflect.ts:76-82`](../vendor/cordis/src/reflect.ts#L76-L82)）现场构造一个原生 `Error`，**并把它的栈裁到调用者**。这段代码就是 vendor manifest 里的 **U3** 条目（提前合入上游 cordis#280），当时的行为是"每次读取都先抓一个栈"——在 `ctx.on`、`ctx.remote` 这类高频访问上代价明显。

> 💡 这是 DSH 代码库里很典型的一个模式：**热路径上不为错误路径买单**。

---

## 2.4 Service：注册即 effect

### 基类只做三件事

[`service.ts:45-62`](../vendor/cordis/src/service.ts#L45-L62)：

```ts
constructor(protected ctx: Context, name: string) {
  name ??= this.constructor['provide'] as string

  let self = this
  const tracker: Tracker = { associate: name, property: 'ctx' }
  if (self[symbols.invoke]) {                    // ① 让服务本身可调用（如 ctx.logger()）
    self = createCallable(name, joinPrototype(Object.getPrototypeOf(this), Function.prototype), tracker)
  }
  self.ctx = ctx
  self.name = name
  defineProperty(self, symbols.tracker, tracker)

  self.ctx.reflect.provide(name, self, this[symbols.check])   // ② 注册
  return self
}
```

三点值得注意：

1. `abstract class Service<out T = never>` 的 `T` 是**phantom 类型参数**——它只用来承载 intercept 元数据的类型（`declare [symbols.metadata]: T`），运行时不占位。
2. `[symbols.invoke]` 让服务实例变成可调用对象。`ctx.logger('name')` 就是这条路。
3. `constructor` 里 `return self` —— 和 Context 一样，**你拿到的不一定是原始实例**。

### provide 在 effect 里登记

[`reflect.ts:324-359`](../vendor/cordis/src/reflect.ts#L324-L359)。关键片段：

```ts
provide(name: string, value?: any, check?: () => boolean) {
  return this.ctx.fiber.effect(() => {
    ...
    this.ctx[symbols.root][symbols.isolate][name] ??= Symbol(name)   // 根上分配稳定标签
    const key = this.ctx[symbols.isolate][name]
    const impl: Impl = { uid: ++this._implCounter, name, value, ctx: this.ctx, check, isolate: key, dependents: new Set() }
    if (this.store[key]) {
      throw new Error(`service "${name}" has been registered at <${this.store[key].ctx.fiber.name}>`)
    }
    this.store[key] = impl
    this.ctx.fiber.provisions.add(impl)
    if (this.ctx.fiber.state === FiberState.ACTIVE) {
      this.notify([name])                                 // 唤醒等待这个服务的 fiber
    }
    return async () => { ... }                            // ← disposer
  }, `ctx.provide(${JSON.stringify(name)})`)
}
```

三个设计要点：

- **服务的存储按 `isolate` 标签分槽**（`this.store[key]`，`store` 的类型是 `Dict<Impl, symbol>`）。这就是"同一个服务名可以有多个实现"的实现方式。
- **重复注册抛错**。所以一个隔离域内只能有一个 `ctx.shell`。DSH 的包 README 里反复出现的那句 "loading a second throws, cordis' standard duplicate-service behavior" 就是指这里。
- 注册和注销包在同一个 `fiber.effect()` 里，label 是 `ctx.provide("shell")`。**卸载顺序、诊断标签都由这个 effect 统一管理。**

### Service Definition 长什么样

DSH 的 seam 里，Service Definition 就是一个抽象类。看两个真实例子。

**例 1：[`packages/spill/spill/src/index.ts`](../packages/spill/spill/src/index.ts)（58 行，最小形态）**

```ts
// ① 声明合并：把服务挂到 Context 类型上
declare module '@deepseek-ai/cordis' {
  interface Context {
    spillStore: SpillStore
  }
}

// ② 抽象服务：只定义 WHAT，不定义 HOW
export abstract class SpillStore extends Service {
  constructor(ctx: Context) {
    super(ctx, 'spillStore')          // ← 服务名在这里
  }

  abstract saveText(input: SaveTextSpill): Promise<SpillRef>
}

export default SpillStore             // ← service 包 default-export 服务类
```

它的 JSDoc 把边界写得极其清楚，值得作为写定义时的范本：

> The Service Definition is deliberately minimal: `saveText` and nothing else. It owns NO retention policy (that is `@deepseek-ai/dsh-output-retention`), NO tool-result replacement (that is `@deepseek-ai/dsh-spill-policy`), and NO retrieval or search API.

**例 2：[`packages/shell/shell/src/index.ts`](../packages/shell/shell/src/index.ts)（96 行，DSH 公认的模板）**

```ts
export abstract class ShellExecutor extends Service {
  constructor(ctx: Context) {
    super(ctx, 'shell')
  }

  get sandboxMode(): SandboxMode | undefined { return undefined }

  /** Apply implementation-owned defaults and caps to a request before execution. */
  abstract resolve(request: ShellExecRequest): ShellExecSpec

  /** Prepare and spawn the command under its resolved deadline. */
  abstract execute(spec: ShellExecSpec): Promise<ShellExecution>
}
```

注意 **`resolve(request) → spec` 这一步是分开的抽象方法**。这不是风格问题，而是 [`AGENTS.md`](../AGENTS.md#conventions) 的硬规定：

> **Explicit > implicit at package boundaries**: defaulting is an explicit `resolve(request): Spec` step in the owning implementation, never a hidden `?? default` inside `run()` (**the `dsh-shell` request/spec split is the template**).

设计意图：调用方给的是"我想要的"，实现方补全为"实际要执行的"。**补全逻辑是可见、可测试的**，而不是埋在 `run()` 里的一堆 `??`。

---

## 2.5 Inject：用依赖声明取代启动顺序编排

### 声明归一化

插件可以用数组或对象声明依赖（[`registry.ts:19`](../vendor/cordis/src/registry.ts#L19)）：

```ts
export type Inject<M = Dict> = (keyof M)[] | { [K in keyof M]?: M[K] }
```

[`Inject.resolve`](../vendor/cordis/src/registry.ts#L71-L89) 把它统一成 `name → interceptConfig | null` 的 map，并支持原型链继承（`symbols.checkProto` 标记），所以子类可以给父类的 `inject` 追加声明。

### epoch：依赖状态的指纹

这是 Cordis 自动编排启动顺序的核心机制，只有 30 行，但值得逐行读。

[`fiber.ts:639-668`](../vendor/cordis/src/fiber.ts#L639-L668)：

```ts
_refresh() {
  let epoch = `${this._revision}`
  for (const name of Object.keys(this.inject)) {
    const impl = this._store[name]
    if (!impl) {                       // 任一依赖不可用
      epoch = INACTIVE
      break
    }
    epoch += ':' + impl.uid            // 依赖身份进指纹
  }
  this._setEpoch(epoch)
}

private _setEpoch(epoch: string) {
  const oldEpoch = this._runner.epoch
  if (epoch === oldEpoch) return
  if (this._error) return              // 失败的 fiber 只能靠 update() 恢复
  this._runner.epoch = epoch
  if (this.inertia) return             // 有进行中的转换，交给它收尾
  this._updateState(() => {
    if (epoch !== INACTIVE && oldEpoch === INACTIVE) {
      this.inertia = this._reload()    // 从不可用→可用：加载
      return FiberState.LOADING
    } else {
      this.inertia = this._unload()    // 反向：卸载
      return FiberState.UNLOADING
    }
  })
}
```

**`epoch` 是一个字符串指纹**：`"<revision>:<dep1.uid>:<dep2.uid>"`。

由此推出几个重要行为：

- 依赖**换了一个实现**（uid 变了）→ epoch 变 → 插件**自动重新加载**。这就是 [`docs/cordis-tutorial/03-services.zh.md`](../docs/cordis-tutorial/03-services.zh.md) 那一节 "加载后仍会跟踪依赖关系" 的含义。
- 依赖**消失** → epoch 变 `INACTIVE` → 自动卸载。
- 依赖**没变** → epoch 相同 → **什么都不做**（幂等）。

`_checkImpl`（[`fiber.ts:625-637`](../vendor/cordis/src/fiber.ts#L625-L637)）还支持**可用性断言**：如果服务注册时带了 `check` 回调而它返回 false，这个依赖就算不可用。

### 谁的依赖变了？—— notify

[`reflect.ts:368-387`](../vendor/cordis/src/reflect.ts#L368-L387)，服务注册/注销时触发：

```ts
notify(names: string[], filter = (ctx, name) => ctx[symbols.isolate][name] === this.ctx[symbols.isolate][name]) {
  for (const runtime of this.ctx.registry.values()) {
    for (const fiber of runtime.fibers) {
      let hasUpdate = false
      for (const name of names) {
        if (!(name in fiber.inject)) continue      // 不关心这个服务的 fiber 直接跳过
        if (!filter(fiber.ctx, name)) continue     // 隔离域不匹配也跳过
        hasUpdate = true
        fiber._checkImpl(name)
      }
      if (!hasUpdate) continue
      fiber._refresh()                              // 重算 epoch
    }
  }
  for (const name of names) {
    const self: Context = Object.create(this.ctx)
    self[symbols.filter] = (target) => filter(target, name)
    this.ctx.events.emit(self, 'internal/service', name, this._getImpl(name, false)?.value)
  }
}
```

注意最后一段：**通知本身就是一次带 scope 过滤器的 `internal/service` 事件**。这解释了 DSH 的 scope 机制为什么能工作——它复用了 Cordis 的 filter。

---

## 2.6 Effect：可逆副作用与 teardown 顺序

### 契约

[`fiber.ts:443-446`](../vendor/cordis/src/fiber.ts#L443-L446) 的 JSDoc 就是契约：

> `execute` runs immediately; the disposers it produces are collected and run **(in reverse order)** either when the returned disposer is called or when the fiber unloads, whichever comes first. Calling the disposer twice is a no-op.

### 四种可接受的形状

[`fiber.ts:113-123`](../vendor/cordis/src/fiber.ts#L113-L123)：

```ts
export type Effect<T = any> = SyncEffect<T> | AsyncEffect<T>
type SyncEffect<T = any>   = Disposable<T> | Iterable<Disposable<T>, void, void>
type AsyncEffect<T = any>  = Promise<Disposable<T>> | AsyncIterable<Disposable<T>, void, void>
```

即：**直接返回 disposer** / **返回 Promise\<disposer\>** / **同步生成器** / **异步生成器**。

`_execute`（[`fiber.ts:384-428`](../vendor/cordis/src/fiber.ts#L384-L428)）按类型分派。对生成器它逐个 `safeCollect(result.value)`——**yield 一个就登记一个**，所以异步生成器可以在长时间运行中陆续注册资源。

### 反向执行与顺序保证

[`fiber.ts:455-470`](../vendor/cordis/src/fiber.ts#L455-L470)：

```ts
const dispose = () => {
  if (disposing) return disposalTask          // 幂等
  disposing = true
  let task!: void | Promise<void>
  for (const disposable of disposables.splice(0).reverse()) {   // ← 反向
    if (task) {
      task = task.then(() => runDisposable(disposable))          // 串行：等前一个完成
    } else {
      const result = runDisposable(disposable)
      if (isObject(result) && 'then' in result) task = result as any
    }
  }
  return disposalTask = task
}
```

两个细节：

- `.splice(0).reverse()` —— **后注册的先销毁**。所以"谁依赖谁，谁后注册"是个有意义的排序。
- 一旦遇到异步 disposer，后续全部改为串行 chained promise。**顺序不会被并发打破。**

而 [`docs/cordis-primer.zh.md:51`](../docs/cordis-primer.zh.md#L51) 给了对应的实践规则：

> 每个注册都应有对应的 disposer……**如果 teardown 顺序有要求，请将相关工作放在同一个 effect 中，以确保资源按预期顺序释放。**

因为跨 effect 的顺序只保证"effect 之间反向"，不保证你想要的业务顺序。

### 卸载时的等待：先等消费者，再销毁自己

[`fiber.ts:734-752`](../vendor/cordis/src/fiber.ts#L734-L752) —— 这段是**服务生命周期正确性的关键**：

```ts
private async _unload() {
  // Dependents are notified when this fiber leaves ACTIVE, but may still
  // access its services during their own teardown, so the effects of this
  // fiber are only disposed after every dependent has unloaded.
  while ([...this.provisions].some(impl => impl.dependents.size)) {
    await new Promise<void>((resolve) => this._release = resolve)
  }
  this._release = undefined
  await Promise.all(this._disposables.clear().map(async (dispose) => { ... }))
  ...
}
```

**先等所有 dependent 卸载完，再销毁自己的 effect。** 否则会出现"消费者还在 teardown 中访问已销毁的服务"这类经典竞态。依赖关系（`impl.dependents`）在 `_reload` 里建立（[`fiber.ts:703-708`](../vendor/cordis/src/fiber.ts#L703-L708)）。

### 诊断：effect 树

`effect(execute, label)` 的 label 会形成一棵树。内置 label 有 `ctx.provide("shell")`、`ctx.on("event")`、`ctx.plugin()`、`ctx.mixin("events")`。`getEffects()`（[`fiber.ts:596-600`](../vendor/cordis/src/fiber.ts#L596-L600)）把它导出来做诊断——当某个插件卸载不干净时，这就是你查"谁没释放"的地方。

---

## 2.7 Event：五种分发模式

### 模式表

[`docs/cordis-primer.zh.md:21-27`](../docs/cordis-primer.zh.md#L21-L27)：

| 模式 | 是否 await？ | 分发顺序 | 有返回值？ |
|---|---|---|---|
| `emit` | 否 | 按注册顺序观察 | 否 |
| `waterfall` | 否 | 按注册顺序观察 | 是 |
| `parallel` | 是 | 所有监听器并行 | 否 |
| `serial` | 是 | 按注册顺序，首个 bail 值停 | 是 |
| `bail` | 否 | 按注册顺序，首个 bail 值停 | 是 |

**分发模式是事件公开约定的一部分**（原文）。DSH 用 `@mode` JSDoc 标签记录，让生成的门禁能交叉校验声明与调用点——所以第 5-17 章你会在每个 DSH 事件上看到 `@mode waterfall` 这类标注。

### bail 的判定

[`events.ts:12-14`](../vendor/cordis/src/events.ts#L12-L14)：

```ts
export function isBailed(value: any) {
  return value !== null && value !== false && value !== undefined
}
```

**注意这是个"非空即 bail"的判定**：返回 `0` 或 `''` 也算 bail！写监听器时这是个容易踩的坑。

### waterfall 的实现

[`events.ts:299-316`](../vendor/cordis/src/events.ts#L299-L316) —— 全章最精妙的 18 行：

```ts
waterfall(...args: any[]) {
  const [thisArg, hooks] = this._resolve('waterfall', args)
  const inner = args.pop()                      // 最后一个参数是内置行为
  let index = 0
  const dispatch = () => {
    while (hooks[index]?.removed) index++       // 跳过已注销的
    const hook = hooks[index++]
    if (!hook) return inner()
    let called = false
    const next = () => {
      if (called) throw new Error('next() called multiple times')   // ← 硬约束
      called = true
      return dispatch()
    }
    return Reflect.apply(hook.callback, thisArg, [...args, next])
  }
  return dispatch()
}
```

**为什么 `next()` 必须被调用**——[`docs/cordis-primer.zh.md:33-39`](../docs/cordis-primer.zh.md#L33-L39)：

> 调用 `next()` 会执行下游监听器；下游返回值通过 `next()` 返回当前包装层，可由该层包装后继续向外返回。**不调用 `next()` 直接返回则短路。**
>
> 对于单决策事件，短路是设计意图。策略监听器在拥有决策权时可以不调用 `next()` 直接返回，而仅做标注或观察的监听器**必须委托**。

所以 DSH 才会在 [`AGENTS.md`](../AGENTS.md#conventions) 里写成一条硬规矩：

> **Waterfall listeners MUST call `next()`** to delegate; returning without it short-circuits the chain.

**这不是风格建议，而是会静默改变行为的功能性约束。** 你写"只是观察一下"的监听器却忘了 `next()`，下游内置行为就不会执行——而且不报错。

`next()` 重复调用直接抛错，也防止了中间件重复执行。

### emit 的错误处理

[`events.ts:242-257`](../vendor/cordis/src/events.ts#L242-L257)：

```ts
emit(...args: any[]) {
  const [thisArg, hooks, name] = this._resolve('emit', args)
  const errors: any[] = []
  for (const hook of hooks) {
    if (hook.removed) continue
    try {
      const result = Reflect.apply(hook.callback, thisArg, args)
      if (isObject(result)) {
        Promise.resolve(result).catch((error) => hook.ctx.logger.error(error))
      }
    } catch (error) {
      errors.push(error)
    }
  }
  aggregate(name, errors)
}
```

**语义很讲究**：一个监听器抛错**不会**阻止其它监听器运行；同步异常收集完后作为**一个 `AggregateError`** 抛出（[`events.ts:16-20`](../vendor/cordis/src/events.ts#L16-L20)），而异步 rejection 走该监听器自己的 logger，不会变成 `unhandledRejection`。

这条也是 vendor **U4** 条目提前合入上游 cordis#396 的内容。

### scope 过滤发生在 dispatch 之前

[`events.ts:184-194`](../vendor/cordis/src/events.ts#L184-L194)：

```ts
private _resolve(type: string, args: any[]) {
  const thisArg = typeof args[0] === 'object' || typeof args[0] === 'function' ? args.shift() : null
  const name: string | symbol = args.shift()
  if ((typeof name !== 'string' || !name.startsWith('internal/')) && this._hooks['internal/dispatch']?.length) {
    this.emit('internal/dispatch', type, name, args, thisArg)
  }
  const filter = thisArg?.[Context.filter]
  const hooks = (this._hooks[name] || [])
    .filter(hook => hook.global || !filter || filter.call(thisArg, hook.ctx))
  return [thisArg, hooks, name] as const
}
```

第一个参数可以是一个"带 filter 的 thisArg"。`hook.global` 的监听器绕过滤。**DSH 的 agent scope 就是靠这个机制做"只把事件发给相关 agent 的监听器"**（第 7 章详述）。

### hook.removed 的意义

[`events.ts:209-215`](../vendor/cordis/src/events.ts#L209-L215)：

```ts
return hooks.map(hook => (...args: any[]) => {
  if (hook.removed) {
    if (type === 'waterfall') return args.at(-1)()    // ← 注意这里
    return
  }
  return Reflect.apply(hook.callback, thisArg, args)
})
```

**一次分发开始后，中途被注销的监听器不会再执行；如果是 waterfall，它会替你把 `next()` 传下去。** 否则注销一个中间件会导致整条链断掉。

### on 的两个开关

[`events.ts:122-127`](../vendor/cordis/src/events.ts#L122-L127)：

```ts
export interface EventOptions {
  prepend?: boolean   // 插到同事件已有监听器之前
  global?: boolean    // 无视 context filter
}
```

`prepend` 何时用？[`docs/cordis-primer.zh.md:37`](../docs/cordis-primer.zh.md#L37)：**仅当监听器必须在普通注册之前运行时才用 `prepend: true`**。

---

## 2.8 isolate 与 intercept：两个正交的作用域机制

这两个概念容易混，但解决的问题完全不同。

### isolate：让同一个服务名有多个实现

[`context.ts:126-130`](../vendor/cordis/src/context.ts#L126-L130)：

```ts
isolate(name: string, label?: symbol) {
  const shadow = Object.create(this[symbols.isolate])
  shadow[name] = label ?? Symbol(name)
  return this.extend({ [symbols.isolate]: shadow })
}
```

它的 JSDoc 把语义写全了：

> Below the returned context, reads and writes of the service `name` resolve against the new label instead of the parent's... **Passing the same `label` to two `isolate()` calls joins their scopes.** The returned context and plugins started below it **never fall back to the enclosing plugin's injected `name`**, even when `label` equals the parent's label; until a provider in the new scope supplies `name`, reading it throws.

三个要点：

1. 默认每次 `isolate()` 生成**新的唯一 symbol** → 全新作用域。
2. 显式传同一个 label → **共享作用域**（这是"把一个服务实例共享给几个子树"的手段）。
3. **隔离之后不会回退到外层**。这是硬边界，不是"优先本级、否则向上找"。

服务的隔离感知判定在 [`service.ts:64-66`](../vendor/cordis/src/service.ts#L64-L66)：

```ts
protected [symbols.filter](ctx: Context) {
  return ctx[symbols.isolate][this.name] === this.ctx[symbols.isolate][this.name]
}
```

### intercept：给某个服务附加元数据

[`context.ts:145-151`](../vendor/cordis/src/context.ts#L145-L151)：

```ts
intercept<K extends InjectKey>(name: K, config: ...): this
intercept(name: string, config: any): this
intercept(name: string, config: any) {
  const intercept = Object.create(this[symbols.intercept])
  intercept[name] = config
  return this.extend({ [symbols.intercept]: intercept })
}
```

元数据的**解析顺序**在 [`service.ts:99-112`](../vendor/cordis/src/service.ts#L99-L112)：

```ts
[symbols.resolveIntercept](): T {
  const values: T[] = []
  let intercept = this.ctx[Context.intercept]
  while (this.name in intercept) {
    if (Object.hasOwn(intercept, this.name)) values.unshift(intercept[this.name])   // 祖先的，近根的在前
    intercept = Object.getPrototypeOf(intercept)
  }
  const value = locate((this as any)[symbols.caller] ?? this.ctx, this.name)?.fiber?.inject[this.name]
  if (!isNullable(value)) values.unshift(value)     // 声明 inject 时带的元数据优先级最低
  const merge = this[symbols.mergeIntercept] ?? Service.prototype[symbols.mergeIntercept]
  return merge.apply(this, values)
}
```

**优先级（从低到高）**：声明 `inject: { name: config }` 时带的 → 祖先 intercept（近根优先）→ ……最终由 `[symbols.mergeIntercept]` 合并（默认浅 `Object.assign`，可覆写）。

> **两者的区别一句话**：`isolate` 管**用哪个实现**，`intercept` 管**同一个实现看到什么配置**。

DSH 用它们做两件大事，第 7 章会展开：

- **agent scope**：每个 agent 一个隔离域，工具注册表按 scope 过滤（shadowing / restriction）。
- **agent preset**：给某个会话不同的能力集合，其中"服务行需要 `isolate` realm"（[`docs/architecture.zh.md:158`](../docs/architecture.zh.md#L158)）。

---

## 2.9 一个完整的 DSH 插件长什么样

### 三种合法形态

[`registry.ts:120-133`](../vendor/cordis/src/registry.ts#L120-L133)：

```ts
/** Function plugin called with `(ctx, config)`. */
export interface Function<T = any> extends Base<T> {
  (ctx: Context, config: T): any
}
/** Class plugin constructed with `(ctx, config)`. */
export interface Constructor<T = any> extends Base<T> {
  new (ctx: Context, config: T): any
}
/** Object plugin with an `apply(ctx, config)` method. */
export interface Object<T = any> extends Base<T> {
  apply(ctx: Context, config: T): any
}
```

`Base`（[`registry.ts:100-111`](../vendor/cordis/src/registry.ts#L100-L111)）提供 `name` / `Config` / `inject` / `provide` / `intercept`。

### 导出形式的硬规则（以及它背后的事故）

[`packages/AGENTS.md`](../packages/AGENTS.md)：

> **Plugin exports:** service packages **default-export their service class**; function plugins **named-export `name` / `inject` / `Config` / `apply` and have no default export**. Mixing the forms makes the Loader **discard the function plugin's namespace**.

这不是理论风险，它已经造成过一次事故，被写成了一份 postmortem：[`docs/postmortem/0001-acp-default-export-drops-inject.md`](../docs/postmortem/0001-acp-default-export-drops-inject.md)。同一份 postmortem 还贡献了第二条规则：

> **Optional services use `ctx.get(name)`.** Reserve `ctx.<name>` for declared injections; the property proxy is topology-sensitive, while strict `ctx.get` reads the global service store.

**为什么 `ctx.<name>` 是"拓扑敏感"的？** 回看 §2.3 的 `locate()`：它沿 fiber 链和 isolate 表走，结果取决于**你在树的哪个位置**。而 `ctx.get()` 走的是 `reflect._getImpl`（[`reflect.ts:284-290`](../vendor/cordis/src/reflect.ts#L284-L290)），直接从 store 按隔离标签取。所以：

- 你需要**依赖保证**（"没有它我就别启动"）→ 用 `inject` + `ctx.name`
- 你需要**可选的、有就用没有就算**的读取 → 用 `ctx.get(name)`

### 一个最小可用骨架

把上面所有机制拼起来，DSH 里一个"提供服务的插件"大致长这样：

```ts
import { Context, Service } from '@deepseek-ai/cordis'

declare module '@deepseek-ai/cordis' {
  interface Context {
    myThing: MyThing
  }
}

export class MyThing extends Service {
  static inject = ['settings']            // 依赖声明：settings 就绪前不加载
  static provide = 'myThing'

  constructor(ctx: Context) {
    super(ctx, 'myThing')
    ctx.effect(() => {                     // 注册即可逆
      const off = registerSomething()
      return () => off()                   // 卸载时撤销
    }, 'myThing: registerSomething')
  }

  doWork() { /* ... */ }
}

export default MyThing
```

而"消费服务 + 注册工具"的插件则是命名导出：

```ts
export const name = 'my-tool'
export const inject = { tools: {} }        // 对象形式：还能带 intercept 元数据

export function apply(ctx: Context, config: Config) {
  ctx.effect(() => ctx.tools.register(myToolDefinition), 'my-tool: register')
}
```

> 注意 `ctx.tools.register(...)` 的返回值直接就是 disposer——这正是 [`AGENTS.md`](../AGENTS.md#conventions) 说的 "a registry's `register()` returns the disposer"。第 7 章会看 `dsh-tools` 的实现。

---

## 2.10 定制化时该记住什么

| 你想做的事 | 用哪个机制 | 不要做什么 |
|---|---|---|
| 加一个新能力（服务） | 定义 `Service` 子类 + `declare module` 扩展 `Context` | 不要用普通 TS `interface` 当 Service Definition（[glossary](../docs/glossary.zh.md#L9) 明确排除） |
| 依赖别的服务 | `inject` | 不要 `import` 具体实现；不要手动编排启动顺序 |
| 加可选依赖 | `ctx.get(name)` | 不要用 `ctx.name`（拓扑敏感） |
| 注册任何东西 | `ctx.effect()` / `ctx.on()`，返回 disposer | 不要裸注册——HMR 会泄漏 |
| 拦截或改写流程 | waterfall 事件，**记得 `next()`** | 不要为了"只观察"而短路 |
| 多个 agent 用不同实现 | `isolate` | 不要靠条件分支模拟 |
| 改配置而不换实现 | `intercept` | 不要 fork 一份 provider |
| 想改 Cordis 本身 | —— | **改 `vendor/` 要在 README 登记 B/U/P 条目**，且几乎总是错的答案 |

---

## 2.11 本章自检

1. `ctx` 是什么类型的东西？为什么构造函数要 `return` 一个 Proxy？
2. `cannot get property "xxx" without inject` 这条报错意味着什么？怎么修？
3. `locate()` 沿哪两个维度查找？为什么遇到"再次 isolate 同名服务"就立即返回 `undefined`？
4. `isSpecialProperty` 放行哪四类属性名？为什么 `_` 开头的字段能直接读？
5. `epoch` 字符串由什么构成？依赖换实现后插件会怎样？
6. `ctx.effect()` 的 disposer 按什么顺序执行？如果一个 effect 返回了异步 disposer，后续 disposer 会并发吗？
7. `_unload()` 为什么要先等 `dependents` 清空？
8. waterfall 监听器忘了调 `next()` 会发生什么？为什么不报错？
9. `emit` 里一个监听器抛错，其它监听器还会执行吗？错误怎么报出来？
10. `isolate` 和 `intercept` 各自解决什么问题？一句话区分。
11. 什么插件该 default export，什么该 named export？混用会怎样？
12. `ctx.someService` 和 `ctx.get('someService')` 有什么区别？各自适用什么场景？

---

## 下一章

第 3 章讲**组装**：profile / bundle / patch 三层如何叠成一棵插件树，[`apps/cli/src/bin.ts`](../apps/cli/src/bin.ts) 怎么启动它，以及 `dsh --profile web --dump-config` 打印出来的东西你能改哪些。那一章会把 Cordis 的 Loader（[`vendor/loader`](../vendor/loader/)）也拉进来——它负责从 `cordis.yml` 读配置并调用 `ctx.plugin()`。
