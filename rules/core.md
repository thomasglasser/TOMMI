# Core Code Style, Organization & Etiquette

## 1. Naming & Terminology
* **Descriptive & Action-Oriented**: Avoid vague names (`null`, `trigger`, `commander`, `d`, `a`, `g`). Use explicit action-oriented names (e.g., `enqueueTransformation`, `normalizeDegreesBetween180`).
* **No Cryptic Abbreviations**: Avoid arbitrary abbreviations (`MLB`, `ent` for `entity`). Standard Minecraft/math abbreviations (`pos`, `rot`, `xRot`, `yRot`, `dist`, `prev`, `curr`) are allowed.
* **American English & Java Conventions**: Use American English (`color`, `synchronize`, `behavior`, `canceled`, `center`, `program`) across all identifiers, comments, and Javadocs. Use `camelCase` methods/variables, `PascalCase` types, and `CAPITAL_SNAKE_CASE` for `public static final` constants.
* **Pluralization**: Be accurate with plurals (e.g., `miraculouses`, `options` for collections).
* **Accessor Naming**: In pure registration/holder/data-wrapper objects (`record`s, keys, holders) and interfaces primarily implemented by records (e.g., `PowerSource`), omit `get`/`is` prefixes (`id()`, `key()`, `powerActive()`). In mutable stateful entities, items, and controllers, use `get<Property>()` for owned subsystems/controls (e.g., `getHideControl()`, `getSummonControl()`, `getFlightTrail()`), never bare verbs/nouns that collide with action methods.
* **Inventory Slot Naming**: Name `InventorySlot` / `BoundInventorySlot` variables and parameters `slot`, not `target` or vague nouns.

## 2. Layout & Structure
* **Class Member Sequence**:
  1. Static constants and fields (top).
  2. Constructors (directly below fields).
  3. Static factory/constructing helpers (`of(...)`, `perching(...)`, `create(...)`) below constructors and before instance methods. Static `builder()` accessors may sit directly above their nested builder class/record.
  4. Instance and helper methods (no strict visibility order; helpers may sit below callers or at the bottom of the method section).
  5. Inner classes, records, and enums at the very bottom below all methods and nested interfaces (do not flag as misplaced even if referenced higher up).
* **Relative Sequence Only**: "Directly below" means no intervening conflicting member (field, instance method, or inner class). Javadocs (`/** ... */`, `///`), annotations, and blank lines belong to the following declaration—never treat them as intervening members or tell authors to move a method onto the blank line after a constructor.
* **Parallel Member Ordering**: In utility, registry, or constants classes with paired members (e.g., static initializer helpers or getters for specific constants), declare helpers/accessors in the exact same relative order as their fields.
* **Method Overload Ordering**: Declare the canonical (most-parameterized) overload first, followed by delegating convenience overloads in descending specificity.
* **Local Classes in Methods**: Do NOT flag local classes inside method bodies (e.g., mutable state capture in lambdas, builder helpers, local context) as overhead or misplaced inner classes.
* **Variable Placement**: Declare variables right above where they are used, not at the top of a method.
* **Single-Statement Braces**: Omit `{}` for single-statement blocks, placing the body indented on the next line (never on the same line as the control statement).
  * Verify the entire block has exactly one statement before suggesting brace removal; multiple statements or local declarations require `{}`.
  * A single call taking a multi-line lambda (e.g., `Optional.ifPresent(v -> { ... })`) counts as one statement and must omit outer braces.
  * Cascading single-statement `if`/`else`/`for`/`while` blocks omit braces at each level unless outer braces are needed to avoid dangling-else ambiguity.
  * NEVER leave a blank line immediately before a closing `}`.
* **Empty Method & Block Bodies (`{}`)**: Empty methods (`public static void init() {}`, no-op handlers, empty constructors) stay `{}` on a single line (enforced by Spotless/Immaculate). NEVER expand them across multiple lines or flag `init()`/lifecycle bootstrap methods as dead code—platform loaders call them to trigger classloading/static initialization.
* **Utility & Constants Classes (No Private Constructors)**: Classes containing only static members (`*Constants`, `*Utils`, `*Tags`, `*Helper`) MUST NOT have explicit private constructors added (IntelliJ recognizes all-static classes natively).
* **Control Flow & Branching**:
  * Combine boolean conditions with `&&`/`||` to avoid unnecessary nested `if` blocks.
  * Use `else if` chains when branching on the same condition, EXCEPT for sequential fallback assignments (`if (x == null) x = ...; if (x == null) x = ...;`).
  * Do NOT flag `else`/`else if` checks as redundant when the preceding `if` used a compound boolean condition (`&&`/`||`).
  * Prefer strict early guard returns (`if (obj == null) return;` / `continue` / `break`) over wrapping method bodies in `if (obj != null) { ... }`.
  * Use `Math.max(val, min)` / `Math.min(val, max)` for single-bound thresholds instead of ternaries (e.g., `count > 0 ? count : 1`).
* **Spacing & Section Comments**: Avoid unnecessary blank lines. Use concise single-line section headers (e.g., `// Shaders`), never decorative ASCII borders/banners.

## 3. Code Cleanliness & DRY
* **Imports & Qualification**: Import classes rather than using fully qualified inline names, except nested types via their imported outer class (`Outer.Inner`) and `{@link ...}` Javadoc references to types unused in code. Do NOT use `var` or static imports.
* **`this.` Qualification**: Omit `this.` unless resolving shadowing/collision with a parameter or local variable. ALWAYS verify parameter and local names before suggesting removal—never strip `this.` where it would turn `this.holder.is(holder)` into `holder.is(holder)`.
* **Verify Implementation Before Flagging**: Inspect internal implementations before calling helpers/APIs incorrect, redundant, or side-unsafe.
* **Inlining**: Inline single-use variables, single-call wrapper methods, and one-off registration constants/callbacks/anonymous implementations directly inside `onRegister*` listeners (or keep helpers `private` inside `*Events`). Extract an accessor call that stands in for a field (e.g., `event.getEntity()`, `getMainHandItem()`) into a local variable ONLY when executed more than once on the same path; NEVER extract calls used once or residing in mutually exclusive branches (`if`/`else`, or separated by unconditional `return`/`break`).
* **Redundant Guard Flags**: Do NOT introduce single-use transient booleans (`boolean shouldDo = cond; if (shouldDo)`) unless prior state mutation would alter the condition.
* **DRY & Inheritance Constraints**: Extract duplicated logic into parent classes or utilities. For extensible interfaces operating on specialized holder subclasses, extract an abstract base class to centralize `instanceof`/casting and delegate to protected typed methods.
  * NEVER suggest a shared base class across classes that already extend distinct parents (Java single inheritance); suggest composition or interface defaults instead.
  * NEVER suggest delegating covariant specialized registrars (e.g., `FabricItemsRegistrar` returning `ItemHolder<I>`) to a generic base registrar returning `ExtendedHolder<T, I>`—it breaks covariance and forces redundant wrapping/casts; deduplicate in the common API base (`Registrar<T>`).
* **SPI Signatures**: NEVER suggest stripping parameters (e.g., `ResourceKey`) from low-level SPI interfaces (`RegistrationService`) to match higher-level consumer convenience overloads.
* **No Redundant Overrides & Dead Code**: Remove overrides that only call `super.method()`. Do not commit commented-out code, unused variables, or unused generic parameters (exempting empty `init()`/lifecycle hooks).
* **Direct Cause Attribution**: Tie effects directly to their cause (passed source, call scope, stored ID)—never guess from timing, proximity, or resemblance.
* **Return Types & Complementary Predicates**: Return informative types or booleans rather than relying on side effects. Define one canonical predicate and implement its complement via negation (`return !isNested();`).
* **Context Decoupling on Bound Abstractions**: Do NOT pass redundant environment parameters (`Level`, `ServerLevel`) to methods that only interact with a bound holder/target already encapsulating its context.
* **Interface `Supplier` Overloads & Meaningful Defaults**: Declare `Supplier<? extends T>` overloads once as `default` methods on the interface rather than duplicating across implementations. Reserve `default` methods for optional hooks/fallbacks, never meaningless stubs for required getters/setters.
* **Typed Generic Builders**: Parameterize polymorphic codec builder interfaces with `<T>` to preserve concrete subtypes from `.build()`. Restrict internal constructors/result builders to `private` or `@ApiStatus.Internal`.
* **Singleton Strategy Classes**: Stateless singleton implementations of strategy/behavior interfaces (e.g., `LuckyCharmBehavior`) MUST be standard classes with a `private` constructor and `public static final INSTANCE`, never empty zero-field `record`s.

## 4. Review Etiquette & Accuracy Guards
* **Actionable Comments Only**: NEVER post "no action needed", "just noting", or pure praise comments. Every comment must propose a concrete change.
* **PR Description Is Not Authority**: Do NOT suggest changing correct terminology/grammar solely to match phrasing in the PR description.
* **Inspect Added Code Only & Avoid Before/After Inversion**: Evaluate newly added/modified lines (`+`), never removed lines (`-`). When code moved, evaluate its NEW final position.
* **Verify Full Scope Before Claiming Bugs**:
  * **Control Flow**: Confirm calls/loops are not mutually exclusive (early `return`, `break`, separate `if`/`else`) before flagging repetition or missing early returns.
  * **Usage**: Check the entire file/class outside the diff hunk before claiming a method, field, or parameter is unused (remember event postings, overrides, factories, and functional-interface callback params like `key -> sup.get()`).
  * **Return Types & Nullability**: NEVER guess that `.level()` returns base `Level` instead of `ServerLevel`, or that container/attachment `get(key)` returns `null` (many act as `getOrCreate`). Verify declarations first; if unavailable and code compiles cleanly, assume valid/type-safe.
* **Trust the Compiler & Fix IDE Warnings**: All PRs compile cleanly via Gradle; NEVER report syntax/compile errors, duplicate declarations, or missing imports. Never ignore yellow/red IDE warnings (e.g., `ResourceKey` vs. `ResourceLocation`).
