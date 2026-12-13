# Automated Testing & GameTests

* **Strict Test Tier Separation**: Keep serverless pure-logic tests in JUnit (`src/test`) without `EphemeralTestServerProvider`, and run server-, registry-, config-, recipe-, or `SavedData`-dependent checks in `gameTestServer` (`src/gametest`). NEVER relax production visibility (`public`) or introduce headless `overworld == null` guards solely to satisfy unit tests.
* **GameTest Assertion Argument Order**: `GameTestHelper.assertValueEqual(actual, expected, valueName)` MUST pass `actual` before `expected` (inverse of JUnit `assertEquals`) with a noun-phrase `valueName`.
* **Gametest Sub-Mod Metadata & Naming**: Mirror main mod metadata substitution for the `gametest` source set (`src/gametest/templates/META-INF/neoforge.mods.toml`) and keep `<mod_id>_gametests` consistent across `@Mod`, `build.gradle`, and `enabledGameTestNamespaces`.
