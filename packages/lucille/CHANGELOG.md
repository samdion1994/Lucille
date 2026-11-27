# Changelog

All notable changes to lucille are recorded here. From 1.0.0 on, release-please
writes each entry from the Conventional Commits merged since the previous
release (see `.github/workflows/release-please.yml`).

## [2.0.0](https://github.com/samdion1994/Lucille/compare/v1.0.0...v2.0.0) (2026-11-27)


### ⚠ BREAKING CHANGES

* **cli:** the `lucille` command is now `lu`.
* the package, module and command are now `lucille`.

### Features

* add the Lucille dog logo to the README and the floorplan map ([a6ec2ce](https://github.com/samdion1994/Lucille/commit/a6ec2ceeb713c6e7a9b91077f09508c8354951a5))
* **cli:** shorten the command to lu ([66757f9](https://github.com/samdion1994/Lucille/commit/66757f978977aa19f6e7ff67ae7275075083c239))
* **floorplan:** add open-in-code rule icons and IMS/DB2 format layouts ([4f48fb1](https://github.com/samdion1994/Lucille/commit/4f48fb14b6cb42889b918559a79509daf99c2804))
* **floorplan:** business-domain Analyst view, IMS/DB2 format layouts, and rule code links ([ad831f5](https://github.com/samdion1994/Lucille/commit/ad831f589cdfc3353b9560db3e28c78b0fa976b1))
* **floorplan:** polish analyst domain areas, data drill-downs, language icons, and rules panel ([4ccb4de](https://github.com/samdion1994/Lucille/commit/4ccb4dee8e193658a6151520f743c10ff2f0989b))
* **floorplan:** separate Analyst functional view from Developer technical view ([2033921](https://github.com/samdion1994/Lucille/commit/2033921b0350f9fa5b2d08f4f1110c3ebb0d5868))
* **floorplan:** show the Lucille logo in the map header and browser tab ([81c9eeb](https://github.com/samdion1994/Lucille/commit/81c9eebd64350b886fa74c83d4a3f124d998b27a))


### Bug Fixes

* **core:** take System32 from GetSystemDirectoryW, not %SystemRoot% ([91c5d84](https://github.com/samdion1994/Lucille/commit/91c5d842b3a779879de830eb153fae8f2d9aeafe))
* **floorplan:** keep the mapped repository's agent settings out of the Ask bar ([82bb642](https://github.com/samdion1994/Lucille/commit/82bb642ad5d82f4c77475c0ccbf5abc0da417e7d))
* **floorplan:** keep the mapped repository's agent settings out of the Ask bar ([61d5bea](https://github.com/samdion1994/Lucille/commit/61d5beaf8632068e4c06b4943723a8d9d39d7cdb))
* **mock:** give a stale race winner's recreate no rerun ([995b18d](https://github.com/samdion1994/Lucille/commit/995b18daf3f309814fabfbee8de09aea0b65163a))
* **mock:** give a stale race winner's recreate no rerun ([b59618c](https://github.com/samdion1994/Lucille/commit/b59618c502816ac95d24ced2571db60a5f00a59b))
* **mock:** start git, docker and taskkill by absolute path ([fb8b68b](https://github.com/samdion1994/Lucille/commit/fb8b68be2b9399b2236e61da97e6d620553f993e))
* **mock:** start git, docker and taskkill by absolute path ([122566f](https://github.com/samdion1994/Lucille/commit/122566f6b6dd963962376ddfa5298796d454e508))
* **mock:** watch the FIFO path too and keep trace reader failures out of the excepthook ([8e5fba6](https://github.com/samdion1994/Lucille/commit/8e5fba6843093f615f74861f64bfd650aeece84e))
* **mock:** watch the FIFO path too and keep trace reader failures out of the excepthook ([4d9c90b](https://github.com/samdion1994/Lucille/commit/4d9c90b5595829fdc3b11615f7d6da54fef25de7))


### Documentation

* add the Lucille dog logo ([04aaa23](https://github.com/samdion1994/Lucille/commit/04aaa232de5216ef7427b2891ae3f9bc312d5ac5))
* **floorplan:** say which Ask bar engines ignore the repository's agent settings ([9095ef5](https://github.com/samdion1994/Lucille/commit/9095ef5312944ee57af544b8186db049bb8710d4))


### Code Refactoring

* rename zlens to lucille ([fb1c471](https://github.com/samdion1994/Lucille/commit/fb1c471ab9fdf9697c39f4a205dd8bb6649b5922))

## 1.0.0

The first version under one distribution: the COBOL, JCL, PL/I and HLASM
parsers and analyzers, the COBOL unit-test runner (`lu mock`), the MCP
server and the `lucille` command line, merged from their former repositories.
Changes before this release are recorded per language under
`packages/lucille/design/<lang>/` and in the `.okf/<lang>/log.md` files.
