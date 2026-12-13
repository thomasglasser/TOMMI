# Java Standards & Language Conventions

## 1. Collections & FastUtil
* **Avoid Default Collections**: Avoid standard `ArrayList` and `HashMap` in favor of FastUtil or Guava equivalents (e.g., `ObjectArrayList`, `ObjectOpenHashSet`, `Object2ObjectOpenHashMap`) to minimize boxing and memory overhead.
* **Intelligent Selection: `ObjectOpenHashSet` vs. `ReferenceOpenHashSet`**:
  * **General Default (`ObjectOpenHashSet` / `Object2*OpenHashMap`)**: Use `ObjectOpenHashSet` by default for general objects, API-facing sets, records, holders (`ExtendedHolder`), and any types that implement value-based `equals()` and `hashCode()`.
  * **When to Prefer `ReferenceOpenHashSet` (Peak Performance)**: `ReferenceOpenHashSet` uses pointer equality (`==`) and `System.identityHashCode()`, which is significantly faster than virtual `equals()` calls. Strongly prefer `Reference*` collections ONLY when the element/key type is guaranteed to be:
    1. **Singleton Registry Objects**: Vanilla and mod registry entries that exist as single instances in memory (e.g., `Item`, `Block`, `MobEffect`, `EntityType`, `SoundEvent`, `Enchantment`).
    2. **Java Enums**: Enum constants (e.g., `Direction`, `DyeColor`, `InteractionHand`, `EquipmentSlot`).
    3. **Live Entity & Instance Tracking**: Active runtime instances where identity comparison is intentional (e.g., `Entity`, `Player`, `BlockEntity`, `Level`, `AbstractContainerMenu`).
  * **When MUST Use `ObjectOpenHashSet` (Value Equality)**: NEVER suggest `Reference*` collections for types where distinct object instances can represent the same logical value:
    1. Identifiers & Keys: `ResourceLocation` / `Identifier`, `ResourceKey`, `TagKey`.
    2. Value Wrappers & Holders: `ExtendedHolder`, `Holder`, `Optional`, custom wrapper records.
    3. Primitives & Math: `String`, `UUID`, `BlockPos`, `Vec3`, `Vector3f`, components.
* **Immutability for Public APIs & Collection Queries**: ALWAYS prefer Guava immutable collection types (`ImmutableList`, `ImmutableSet`, `ImmutableMap`) or custom unmodifiable wrapper classes that clearly communicate immutability in their class name/API (e.g., `ImmutableCollectionView`) for public APIs and collection queries. When gathering items or elements from providers/containers (e.g., `collect*()`, `get*Targets()`), ALWAYS return `ImmutableSet<T>` or `ImmutableList<T>`. NEVER use or suggest raw mutable collections (`ObjectArrayList`, `ArrayList`, `HashSet`) or generic mutable interface types as public API return signatures.
* **LinkedHashSet & Sequenced Collections**: Do NOT flag standard `LinkedHashSet` as a violation of FastUtil collection rules when sequenced operations (such as `reversed()`) or `SequencedSet` compatibility are required; FastUtil's `ObjectLinkedOpenHashSet` does not support these methods.
* **Redundant View Delegation Elimination**: When an enclosing class or manager exposes an unmodifiable collection view (e.g., `ImmutableMapView<K, V>` or `ImmutableSetView<T>`), NEVER introduce redundant forwarding getters on the enclosing class (e.g., `*KeySet()`, `*Values()`, `*EntrySet()`). Callers MUST query the view directly.

## 2. Language Features & APIs
* **Javadoc & Documentation Comment Conventions**:
  * **Java 21 vs. Java 23+ (Markdown Javadocs)**:
    * **Java 21 (e.g. Minecraft 1.21.x)**: ALWAYS use standard Javadoc syntax. Use `/** javadoc */` single-line format exclusively for concise single-line Javadocs to remain clean without being messy. NEVER use `///` comments in Java 21 as they are treated as non-doc comments. Multi-line documentation MUST use standard `/** ... */` block syntax.
    * **Java 23+ (e.g. Minecraft 26.1 which uses Java 25)**: EXCLUSIVELY use Markdown documentation comments (`///`) for all single-line and multiline documentation. NEVER use legacy `/** ... */` syntax in Java 23+ codebases.
  * **Javadoc Scope**: Javadocs are NOT required on private members, private helper methods, or private inner classes/records. Do NOT suggest adding Javadocs to private members.
  * Class Javadocs are expected on APIs and core abstractions, but implementation details (`impl`) do not need them unless necessary.
  * Place separate sentences on separate lines within Javadocs.
  * **Single-Sentence Javadocs**: Do NOT flag single-sentence Javadocs (including `@return` tags or descriptions containing commas/clauses) as having multiple sentences, and NEVER suggest expanding a single-sentence `/** ... */` Javadoc into a multi-line block.
  * Place Javadocs on the methods/classes themselves, not on registry entries.
  * ALWAYS adhere to standard American English spelling and grammar in Javadocs, comments, and parameter descriptions.
* **Optional Usage**:
  * **Optional Unwrapping Shadowing**: Do NOT flag local variables that shadow an `Optional` field or parameter when storing the unwrapped value (e.g., `HolderSet<Kamikotization> kamikotizations = this.kamikotizations.get();`); unwrapping an `Optional` into a local variable of the same name is acceptable.
  * **Optional.ifPresent Usage**: Do NOT flag `Optional.ifPresent(...)` or suggest replacing it with `isPresent()` and `.get()` checks to avoid lambda allocations; `ifPresent` is cleaner and the performance overhead is negligible outside of per-tick hot paths.
  * **Avoid `isPresent()` Followed by `.get()`**: NEVER check `optional.isPresent()` followed immediately by an unconditional `optional.get()`. ALWAYS use functional composition methods like `.ifPresent(...)`, `.orElse(null)`, `.map(...)`, or `.flatMap(...)` to handle presence cleanly without verbose double-lookup patterns.
  * **Optional Nullable Lookup Semantic Pitfall**: When resolving an optional query whose lookup function can return `null` (e.g., `level.getEntity(...)`, `level.getPlayerByUUID(...)`), NEVER write `optional.map(lookup).orElse(fallback)`. In Java's `Optional.map()`, a `null` mapper return value converts to `Optional.empty()`, unintentionally triggering the fallback when an explicit ID was provided but not found. ALWAYS use an explicit ternary (`optional.isPresent() ? lookup(optional.get()) : fallback`) or an `if (optional.isPresent())` block to preserve distinct `null` lookup failures.
* **Java Streams & Iteration**:
  * **Avoid Streams in Hot Paths**: Avoid using the Java Streams API (`.stream().filter()...`) in frequently executed code or per-tick loops; use direct for-loops or FastUtil iterators.
  * **Streams in One-Off Events**: Do NOT flag Java Stream API usage in one-off, infrequent event handlers (e.g., `LuckyCharmEvent` or on-demand ability triggers) or datagen providers that are not performance-sensitive or executed per-tick.
  * **Collection & Iterable forEach**: Do NOT flag `.forEach(...)` calls on collections or iterables with single-statement lambdas as anti-patterns or suggest converting them to enhanced for-loops outside of per-tick hot paths; single-statement `forEach` calls are acceptable.
* **Generics**:
  * Avoid raw types. Use `<?>` or properly bounded wildcards when the exact type parameter is not constrained.
  * **Generic Shadowing & Type Checks**: Do NOT flag `instanceof` checks or type casts on generic type parameters inside static methods as redundant when the static method declares its own generic type parameter that shadows or differs from class-level generics.
  * **Explicit Type Arguments for Generic Inference**: Do NOT flag explicit generic type arguments (e.g., `new WatcherSensor<Kwami>()`, `new ItemTemptingSensor<Kwami>()`) or suggest replacing them with the diamond operator (`<>`) when instantiating generic AI sensors, behaviors, or collection-builder arguments; explicit type parameters are often required for Java type inference and entity-specific method resolution.
* **Varargs Batch Registration Overloads**: When an extensible collection, builder, or interest registry commonly accepts multiple handler/source registrations at initialization, ALWAYS provide a `@SafeVarargs` `final` varargs helper (e.g., `addSources(...)`) delegating to the single-entry `add*` method to keep setup call sites concise.
* **Unnamed Variables & Lambda Parameters (`_`)**:
  * **Java 21 Incompatibility (e.g. Minecraft 1.21.x)**: Unnamed variables and patterns (`_`) are a preview feature in Java 21 (JEP 443) and are NOT enabled in standard Java 21 builds. Using `_` as a variable or lambda parameter causes compilation errors (`as of release 9, '_' is a keyword`).
  * **NEVER Suggest `_` in Java 21**: NEVER instruct authors to replace unused lambda parameters, exception variables, or method parameters with `_` in Java 21 / 1.21.x codebases.
  * **Functional Interface Conformance**: When a lambda implements a functional interface taking parameters that the lambda body does not consume (e.g. `key -> sup.get()` for `Function<ResourceKey<T>, T>`), keeping the named parameter (such as `key` or `ignored`) is standard, correct, and MUST NOT be flagged as an unused variable.
* **Ad-Hoc Tuple Elimination**: NEVER return or pass primitive or raw object arrays (e.g., `float[] {h, s, v}`, `int[] {dx, dy, dz}`) as ad-hoc tuples for multi-value returns, color conversions, or relative coordinate offsets. ALWAYS declare a descriptive local/nested `record` (e.g., `record Hsv(float hue, float saturation, float brightness)`) or use standard geometric types (e.g., `Vec3i`) with named accessors to maintain strict type safety and readability.
* **Transient Serialization Avoidance**: NEVER use the Java `transient` keyword to mark runtime-only fields or caches. Java serialization is legacy and unused in modern codebases. Rely strictly on explicit serialization frameworks (e.g., NBT, JSON codecs) and simply omit runtime fields from those methods.
* **Primitive FastUtil Maps**: When caching indices or mapping objects to primitives (e.g., `Integer`, `Double`), NEVER use boxed standard Java collections (e.g., `HashMap<T, Integer>`). ALWAYS use FastUtil's primitive-backed maps (e.g., `Object2IntOpenHashMap`) and configure `defaultReturnValue(...)` to eliminate object boxing overhead and null pointer checks.
* **Pattern Matching Switches & Guards**: ALWAYS prefer Java 21 pattern-matching 
`switch` statements and expressions with `when` guards (`switch (obj) { case TypeA a when a.isValid() -> ...; case TypeB b -> ...; default -> ...; }`) over cascading `if (obj instanceof TypeA)` chains for polymorphic dispatch and capability queries.
* **Java 21 `Math.clamp`**: ALWAYS use Java 21's native `Math.clamp(val, min, max)` instead of nested `Math.min(Math.max(val, min), max)` when constraining numerical values within lower and upper bounds.
* **Map Compute Updates**: Prefer `Map#compute` over separate `get` + `put` sequences when computing a replacement value from an existing entry.
* **Redundant Identity Operands**: Omit identity arithmetic operands (`1 * x`, `x + 0`) in index and offset expressions.
