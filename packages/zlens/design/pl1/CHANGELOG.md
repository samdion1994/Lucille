# Changelog

## [2.1.2](https://github.com/Landparty/pl1-parser/compare/v2.1.1...v2.1.2) (2026-11-02)


### Bug Fixes

* **parser:** per-statement FETCH titles and called undeclared parameters ([#47](https://github.com/Landparty/pl1-parser/issues/47), [#48](https://github.com/Landparty/pl1-parser/issues/48)) ([#49](https://github.com/Landparty/pl1-parser/issues/49)) ([9b0d700](https://github.com/Landparty/pl1-parser/commit/9b0d700b7c5a50020a763e26e665eb91e65df79c))

## [2.1.1](https://github.com/Landparty/pl1-parser/compare/v2.1.0...v2.1.1) (2026-11-02)


### Bug Fixes

* function references honour block scoping ([#45](https://github.com/Landparty/pl1-parser/issues/45)) ([6eb899e](https://github.com/Landparty/pl1-parser/commit/6eb899e1db89fcf36fc2fc8d36a3bc104f6ff702))
* function references honour block scoping ([#45](https://github.com/Landparty/pl1-parser/issues/45)) ([08f987f](https://github.com/Landparty/pl1-parser/commit/08f987f3096efda0572ea4a957a38c56319ed807))
* PL/I dependency gaps from the 2026-11-01 issue sweep ([388f18e](https://github.com/Landparty/pl1-parser/commit/388f18e16773c04b4183233c8d41046b7dbabf20))

## [2.1.0](https://github.com/Landparty/pl1-parser/compare/v2.0.0...v2.1.0) (2026-10-30)


### Features

* update project name and author email in configuration files ([0e9a9cd](https://github.com/Landparty/pl1-parser/commit/0e9a9cdf6bd38445429010aac8688c975012abc7))


### Bug Fixes

* keep column-1 code under detected margins; PROC after *PROCESS ([f199f90](https://github.com/Landparty/pl1-parser/commit/f199f90c4bec94555e8354faab66a1c50ad80150))
* **parser:** extract every member of a %INCLUDE list, and quoted names ([3c89f57](https://github.com/Landparty/pl1-parser/commit/3c89f579f4edc836998eebe748866eeb05dcedf4))
* **parser:** give each ParseResult its own statistics and errors ([a4fe1ca](https://github.com/Landparty/pl1-parser/commit/a4fe1ca5b6c5777be0afb90938f38004f561ea5e))
* **parser:** IF/ELSE across %-statements; own statistics per ParseResult ([ce51059](https://github.com/Landparty/pl1-parser/commit/ce510593a61965b490662c496ffa9d041fdaafad))
* **parser:** keep IF/ELSE nesting across %-preprocessor statements ([8637c37](https://github.com/Landparty/pl1-parser/commit/8637c371f6c07864470c526e9b41f3810b7f0c71))
* **parser:** only a statement-initial WHEN opens a SELECT arm ([8552406](https://github.com/Landparty/pl1-parser/commit/8552406471c0c1a710475aa2e168a29b2a3b1da1))
* **parser:** only a statement-initial WHEN opens a SELECT arm ([b0b7b3e](https://github.com/Landparty/pl1-parser/commit/b0b7b3e2cbb023c27854c490dc0d0f5e55c8fb0b))
* **parser:** tell an ENTRY statement from a DECLARE's ENTRY attribute ([d80c975](https://github.com/Landparty/pl1-parser/commit/d80c975614c0f7e0b7e3807d6a29988eb8bd4b35))
* report the real program behind EXTERNAL('x') and FETCH TITLE('x') aliases ([fb75df0](https://github.com/Landparty/pl1-parser/commit/fb75df010df006a21bc26f58ba5fbe683325264e)), closes [#16](https://github.com/Landparty/pl1-parser/issues/16)
* resolve all open bug-hunt issues ([#7](https://github.com/Landparty/pl1-parser/issues/7)-[#31](https://github.com/Landparty/pl1-parser/issues/31)) ([6f3ba91](https://github.com/Landparty/pl1-parser/commit/6f3ba91c46798f1e72ff870f1f0b05353a544ea7))
* resolve EXTERNAL/TITLE aliases against the nearest declaration ([403d948](https://github.com/Landparty/pl1-parser/commit/403d948496373649688e00d4e6c9598d7ddad199))
* resolve the open bug-hunt issues ([#7](https://github.com/Landparty/pl1-parser/issues/7)-[#31](https://github.com/Landparty/pl1-parser/issues/31)) ([28f42af](https://github.com/Landparty/pl1-parser/commit/28f42af730d99374b3bedca71d24314e7bf58c4c))
* **stats:** count lines_processed the way the lexer does ([fb4f580](https://github.com/Landparty/pl1-parser/commit/fb4f5801785e81ee16a2fccf115cc0ee6ce30075))
* **stats:** populate ParseStatistics.lines_processed on parse ([77e6202](https://github.com/Landparty/pl1-parser/commit/77e620203da559753640e4e7cff1c6a77289b934))


### Documentation

* add OKF docs, drift-prevention hooks, and create README ([41d9b59](https://github.com/Landparty/pl1-parser/commit/41d9b59eabd4152b5b3539f884847db1820bf8ed))
* **okf:** audit bundle against current code ([ab457d6](https://github.com/Landparty/pl1-parser/commit/ab457d6c8c729159e63379180209e9b3d3f7a3a4))
* **okf:** audit bundle against current code ([5b094df](https://github.com/Landparty/pl1-parser/commit/5b094df4d538df9f4fde69004a2d934ae56d9e92))
