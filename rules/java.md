# Java Standards & Language Conventions

## 1. Collections & FastUtil
* **Avoid Default Collections**: Prefer FastUtil or Guava (`ObjectArrayList`, `ObjectOpenHashSet`, `Object2ObjectOpenHashMap`) over `ArrayList`/`HashMap`. For primitive values (`Integer`, `Double`), use primitive FastUtil maps (`Object2IntOpenHashMap`) with `defaultReturnValue(...)` to avoid boxing.
* **`ObjectOpenHashSet` vs. `ReferenceOpenHashSet`**:
  * Default to `ObjectOpenHashSet` / `Object2*OpenHashMap` for general objects, API sets, records, identifiers (`ResourceLocation`/`Identifier`, `ResourceKey`, `TagKey`), holders (`ExtendedHolder`, `Holder`), `Optional`, `String`, `UUID`, `BlockPos`, `Vec3`, `Vector3f`, and components.
  * Prefer `Reference*` collections ONLY for guaranteed singletons/identity types: registry entries (`Item`, `Block`, `MobEffect`, `EntityType`, `SoundEvent`, `Enchantment`), enums, and live runtime instances (`Entity`, `Player`, `BlockEntity`, `Level`, `AbstractContainerMenu`).
* **Immutable Public APIs & View Queries**: Return Guava immutables (`ImmutableList`, `ImmutableSet`, `ImmutableMap`) or clearly named immutable view wrappers (`ImmutableCollectionView`) from public APIs and collection queries (`collect*()`, `get*Targets()`). Do NOT expose redundant forwarding getters (`*KeySet()`, `*Values()`, `*EntrySet()`) when an immutable view is already exposed.
* **`LinkedHashSet` & Sequenced Operations**: Do NOT flag `LinkedHashSet` when `SequencedSet` / `reversed()` support is required (`ObjectLinkedOpenHashSet` lacks them).

## 2. Language Features & Documentation
* **Javadoc Format by Java Version**:
  * **Java 21 (MC 1.21.x)**: Standard Javadoc only—single-line `/** javadoc */` for concise single-sentence docs, multi-line `/** ... */` for multi-line blocks. NEVER use `///` in Java 21. Do not flag single-sentence Javadocs (even with commas/`@return`) or ask to expand them.
  * **Java 23+ (MC 26.1 / Java 25)**: Exclusively Markdown `///` comments; never legacy `/** ... */`.
* **Javadoc Scope**: Not required on private members/helpers/inner classes or `impl` internals unless needed; place on APIs/methods/classes (not registry entries), separate sentences onto separate lines, and use American English.
* **`@Nullable` Placement**: Keep `@Nullable` on the same line as the type after modifiers (e.g., `public @Nullable Entity getOwner()`, `@Nullable C resolve(ServerLevel level);`). Never add redundant modifiers (like `public` in interfaces) to work around formatting.
* **`Optional` Usage**:
  * Unwrapping an `Optional` into a same-named local variable is fine.
  * Do NOT flag `Optional.ifPresent(...)` outside per-tick hot paths.
  * NEVER write `optional.isPresent()` followed immediately by `optional.get()`—use `ifPresent`, `orElse(null)`, `map`, or `flatMap`.
  * **Nullable Lookup Pitfall**: Never write `optional.map(lookup).orElse(fallback)` when `lookup` can return `null` (e.g., `level.getEntity`, `getPlayerByUUID`)—`Optional.map` turns `null` into `empty()`, silently firing the fallback. Use a ternary or `if (optional.isPresent())`.
* **Streams & `forEach`**: Avoid `.stream()` pipelines in per-tick hot paths (use for-loops/FastUtil iterators). Streams in one-off events/datagen and single-statement `.forEach(...)` outside hot paths are fine.
* **Generics**: Avoid raw types. Do NOT flag `instanceof`/casts on shadowed method-level generic parameters inside static methods, and do NOT flag explicit generic type args (e.g., `new WatcherSensor<Kwami>()`) when needed for type inference.
* **Varargs Registration Overloads**: Provide `@SafeVarargs` `final` varargs helpers (e.g., `addSources(...)`) delegating to the single-entry `add*` method on multi-handler builders/registries.
* **Unnamed Variables (`_`) in Java 21**: Standard Java 21 does NOT enable unnamed variables (`_`). NEVER suggest replacing unused lambda/exception/method parameters with `_` in Java 21 / 1.21.x codebases; keeping named parameters required by functional interfaces (`key -> sup.get()`) is standard.
* **Ad-Hoc Tuple Elimination**: Never pass/return raw arrays (`float[]`, `int[]`) as ad-hoc multi-value tuples—use a descriptive `record` or `Vec3i`.
* **No `transient`**: Never use Java's `transient` keyword; omit runtime fields from explicit NBT/JSON codec serialization instead.
* **Pattern Matching Switches**: Prefer Java 21 pattern-matching `switch` with `when` guards over cascading `if (obj instanceof ...)` chains.
* **Java 21 `Math.clamp`**: Use `Math.clamp(val, min, max)` instead of chained `Math.min(Math.max(val, min), max)`. Do NOT suggest `Math.clamp` for standalone single-bound `Math.min` or `Math.max`.
* **Map Compute & Identity Operands**: Prefer `Map#compute` over `get` + `put` when deriving replacements from existing entries. Omit identity operands (`1 * x`, `x + 0`).
