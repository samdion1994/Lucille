# Changelog

## [0.3.0](https://github.com/Landparty/hlasm-parser/compare/v0.2.2...v0.3.0) (2026-11-01)


### Features

* expand macro calls and COPY members from a macro library ([#41](https://github.com/Landparty/hlasm-parser/issues/41)) ([c4cc4fb](https://github.com/Landparty/hlasm-parser/commit/c4cc4fbb9687b993f16fdebb08f7b674b68d9b73))


### Bug Fixes

* CALL MF=L list form and the record after REPRO yield no dependency ([bc4c4b1](https://github.com/Landparty/hlasm-parser/commit/bc4c4b1d5685777e5823518886affe74e59426c5))

## [0.2.2](https://github.com/Landparty/hlasm-parser/compare/v0.2.1...v0.2.2) (2026-11-01)


### Bug Fixes

* **build:** publish to PyPI as hlasm-parser ([8fad6d4](https://github.com/Landparty/hlasm-parser/commit/8fad6d413465bca89a75a6c3ac4475cb71eeb931))
* **build:** publish to PyPI as hlasm-parser ([513532e](https://github.com/Landparty/hlasm-parser/commit/513532e490342b86299ff92d03f94b8a85440cce))

## [0.2.1](https://github.com/Landparty/hlasm-parser/compare/v0.2.0...v0.2.1) (2026-10-28)


### Bug Fixes

* resolve all open bug-hunt issues ([#12](https://github.com/Landparty/hlasm-parser/issues/12)-[#35](https://github.com/Landparty/hlasm-parser/issues/35)) ([0fb762f](https://github.com/Landparty/hlasm-parser/commit/0fb762f217a6c388ec286c378609f80e839a71d6))
* resolve the open bug-hunt issues ([#12](https://github.com/Landparty/hlasm-parser/issues/12)-[#35](https://github.com/Landparty/hlasm-parser/issues/35)) ([9f261dd](https://github.com/Landparty/hlasm-parser/commit/9f261dd405d428849cadeafaf1def0983103f090))

## [0.2.0](https://github.com/Landparty/hlasm-parser/compare/v0.1.0...v0.2.0) (2026-10-13)


### Features

* add backend integration section to CLAUDE.md and create workspace configuration file ([5c8b0e2](https://github.com/Landparty/hlasm-parser/commit/5c8b0e21298e9a961bbde5d951669d543a710a82))
* add HLASM language specification and setup script ([2496a12](https://github.com/Landparty/hlasm-parser/commit/2496a12ca1e59a86ee1f9383ee2f4d1375dd1a14))
* add integration contract and known limitations documentation ([969d6d0](https://github.com/Landparty/hlasm-parser/commit/969d6d0cbcec06ce14f2aa5ddc32c301dd70f1f2))
* add release automation with GitHub Actions and configuration files ([b5c0212](https://github.com/Landparty/hlasm-parser/commit/b5c0212f24bacd1ce88e8206aac747de8936954f))
* **deps:** report COPY members as copybook dependencies ([9cfb3e4](https://github.com/Landparty/hlasm-parser/commit/9cfb3e45406bab5c029a813ddf563c5e5397b306)), closes [#20](https://github.com/Landparty/hlasm-parser/issues/20)
* enhance HLASM parser and lexer with logging, improved dependency extraction, and character literal handling ([659a8f3](https://github.com/Landparty/hlasm-parser/commit/659a8f30939f60bcdd7c079b40f21ac6b588dfa9))
* **lucille.asm:** scaffold package with lexer, parser, AST models, and test suite ([4cda3ba](https://github.com/Landparty/hlasm-parser/commit/4cda3ba946f29d2e509b73b0076b6a5daf8bf2c5))
* migrate documentation to .okf directory and create structured knowledge base ([cdff58e](https://github.com/Landparty/hlasm-parser/commit/cdff58e65a062767fb7acf47b35099c6f0e0a9b5))


### Bug Fixes

* **ci:** make Lint and Test green on the base (ruff C401, black, parse(None)) ([54dfa23](https://github.com/Landparty/hlasm-parser/commit/54dfa233ae27ce1817b04b0256ca7e94838360d7))
* **deps:** classify MQSTAT, message-handle MQI verbs, AIBTDLI and AERTDLI ([5eab74a](https://github.com/Landparty/hlasm-parser/commit/5eab74a6f9ecc6403925400ed4644aca45e110b8))
* **deps:** classify MQSTAT, message-handle MQI verbs, AIBTDLI and AERTDLI ([c95a3db](https://github.com/Landparty/hlasm-parser/commit/c95a3dbc05ff19645f61738ae3b6c53eebcb5e80))
* **deps:** no phantom dependencies from .* comments or unresolved EPLOC ([a01e610](https://github.com/Landparty/hlasm-parser/commit/a01e610ca79ad64648b6bd0be639e1226b40ac37))
* **lucille.asm:** resolve 6 code quality issues in lexer, parser, extractor ([530e6aa](https://github.com/Landparty/hlasm-parser/commit/530e6aaa3894d3b3ddac8793ea782b2fa434b880))
* **lexer:** keep a continued comment field out of the operands ([36ce36c](https://github.com/Landparty/hlasm-parser/commit/36ce36c0d85e7b3cdbd9217fe3704ae0e73d51bf))
* **lexer:** keep a continued comment field out of the operands ([5b26cd1](https://github.com/Landparty/hlasm-parser/commit/5b26cd182d71b7c220cb9b02022e6c5aa20bafa2))
* **lexer:** keep EXEC CICS / EXEC SQL command text past the first blank ([d711eb0](https://github.com/Landparty/hlasm-parser/commit/d711eb0945b812c56194319f2cfb030a6621579d))
* **lexer:** merge continuation records and stop slicing fields at fixed columns ([ea94e95](https://github.com/Landparty/hlasm-parser/commit/ea94e95643cabe64db9d549fb8e57bd260214fe3))
* **lexer:** rejoin an EXEC word split at column 71 without a blank ([3b8b1e9](https://github.com/Landparty/hlasm-parser/commit/3b8b1e977ab9c20f12da75a723620b0762677668))
* **packaging:** declare requires-python &gt;=3.11 to match the backend floor ([8c87460](https://github.com/Landparty/hlasm-parser/commit/8c87460c26287762728bc023db3f38edace21026))
* **parser:** upper-case section names and use file stem for unnamed CSECT ([9fe4080](https://github.com/Landparty/hlasm-parser/commit/9fe40803b3049d698dd129f3e4961b2847ae5e08)), closes [#18](https://github.com/Landparty/hlasm-parser/issues/18) [#24](https://github.com/Landparty/hlasm-parser/issues/24)


### Documentation

* add OKF docs, drift-prevention hooks, and homogenize README ([fe944c5](https://github.com/Landparty/hlasm-parser/commit/fe944c5bf6dc36999170d4893cb2fea08a3c4453))
* **contract:** state what the backend adapter does with "copybook" today ([20f8695](https://github.com/Landparty/hlasm-parser/commit/20f86952535afae015d54fa40ceedf59731b12e8))
* **contract:** state what the backend adapter does with "copybook" today ([76e9fde](https://github.com/Landparty/hlasm-parser/commit/76e9fde4b0eeff53a64c5c07ba67584dbc0eab41))
* **okf:** audit bundle against current code ([6a61364](https://github.com/Landparty/hlasm-parser/commit/6a61364e29eb629f804184bb233779f8d6ca36e9))
* **okf:** audit bundle against current code ([2acc943](https://github.com/Landparty/hlasm-parser/commit/2acc94399bcb1901c55faffa515ae0af485ffe30))
* update CLAUDE.md to reflect current implementation state ([40c8b1d](https://github.com/Landparty/hlasm-parser/commit/40c8b1d43a20c16d886c27729b9b467044c659bc))
