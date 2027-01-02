# Changelog

All notable changes to lucille are recorded here. From 1.0.0 on, release-please
writes each entry from the Conventional Commits merged since the previous
release (see `.github/workflows/release-please.yml`).

## [2.10.0](https://github.com/samdion1994/Lucille/compare/v2.9.0...v2.10.0) (2027-01-02)


### Features

* **floorplan:** always-on code search, multi-language hover, and relationship dossiers ([#252](https://github.com/samdion1994/Lucille/issues/252)) ([1f6d346](https://github.com/samdion1994/Lucille/commit/1f6d346572b41ea1de1c77f7b323bc04b6c4ab39))

## [2.9.0](https://github.com/samdion1994/Lucille/compare/v2.8.0...v2.9.0) (2027-01-01)


### Features

* **floorplan:** add integrated code viewer ([#246](https://github.com/samdion1994/Lucille/issues/246)) ([370441f](https://github.com/samdion1994/Lucille/commit/370441f1259555705096526b6c5aa72f6fa4c40d))
* **platform:** modernization platform (field-impact, pr-impact, slice, spec, runtime stats, live mock runner) ([#249](https://github.com/samdion1994/Lucille/issues/249)) ([d605bae](https://github.com/samdion1994/Lucille/commit/d605bae17e64a1327b4880b10f894565f0c2f0a8))


### Bug Fixes

* resolve 64 Wave-4 bugs across MCP security, floorplan, workspace, COBOL, mock, scan, JCL, PL/I, HLASM, and defs ([#247](https://github.com/samdion1994/Lucille/issues/247)) ([46073b1](https://github.com/samdion1994/Lucille/commit/46073b10d81976a982d8be497794e39fbf292553))

## [2.8.0](https://github.com/samdion1994/Lucille/compare/v2.7.0...v2.8.0) (2026-12-29)


### Features

* **cobol,core,scan,workspace:** fix CI & [#203](https://github.com/samdion1994/Lucille/issues/203) scan hangs, add IMS DBD, JCL codebase-graph, dialects, AI guardrails/eval, formatter, lint --fix, and rename ([#239](https://github.com/samdion1994/Lucille/issues/239)) ([4158dba](https://github.com/samdion1994/Lucille/commit/4158dbaf6d1dea99261d2a9a140fd99bbef5f8de))
* **mock,workspace:** add lu mock improve and lu testdata --ai ([#237](https://github.com/samdion1994/Lucille/issues/237)) ([884fd96](https://github.com/samdion1994/Lucille/commit/884fd96a848eda9dc9c34a5e88c44789f3158a0c))
* **mock:** pin gnucobol-3.2-1 release hashes for lu mock setup ([#235](https://github.com/samdion1994/Lucille/issues/235)) ([6b3ca85](https://github.com/samdion1994/Lucille/commit/6b3ca85805e6546013eff371f2f717f74846e519))
* **workspace:** add AI CLI support for floorplan describe --fill and docs --enrich ([#228](https://github.com/samdion1994/Lucille/issues/228)) ([74b63f0](https://github.com/samdion1994/Lucille/commit/74b63f0a91e830b995642ac7d40a345f93043aec))


### Bug Fixes

* **cobol,scan:** classify CALL USING group subordinates under via_group ([#230](https://github.com/samdion1994/Lucille/issues/230)) ([5323c92](https://github.com/samdion1994/Lucille/commit/5323c92ae99156e6b8840c3245aa3cca19f35307))
* **floorplan:** interactive map, CRUD, mobile, offline, and a11y fixes (round 2) ([#238](https://github.com/samdion1994/Lucille/issues/238)) ([95cbe31](https://github.com/samdion1994/Lucille/commit/95cbe314d5991a5f321cfe26dda44b4ffbf413bf))
* **floorplan:** interactive, routing, mobile, and a11y fixes (round 3) ([#240](https://github.com/samdion1994/Lucille/issues/240)) ([2d842c5](https://github.com/samdion1994/Lucille/commit/2d842c53f42d226a6675a09b608bd324bbc898a1))
* **floorplan:** resolve visual, responsive, UX, and accessibility audit issues ([#236](https://github.com/samdion1994/Lucille/issues/236)) ([1b1a691](https://github.com/samdion1994/Lucille/commit/1b1a691e0a3dfa18fc33e174f5489d8c3f6ef30a))
* resolve 42 verified issues across cobol, jcl, pl1, asm, defs, scan, workspace, and mock ([#231](https://github.com/samdion1994/Lucille/issues/231)) ([e000e83](https://github.com/samdion1994/Lucille/commit/e000e832e3662db21b8b722be4b4c5ad57d7de2e))
* resolve 56 Wave-3 bugs across COBOL, mock, core, scan, workspace, MCP, JCL, defs, PL/I, and HLASM ([#244](https://github.com/samdion1994/Lucille/issues/244)) ([4c1ded6](https://github.com/samdion1994/Lucille/commit/4c1ded688f9d710685ecd6db7e1343a0cbae2b23))
* resolve 64 Wave-2 verified issues across cobol, jcl, pl1, asm, defs, scan, workspace, and mock ([#233](https://github.com/samdion1994/Lucille/issues/233)) ([3e72347](https://github.com/samdion1994/Lucille/commit/3e72347175e8c8cecfa244f45cd7fcf34ade01db))

## [2.7.0](https://github.com/samdion1994/Lucille/compare/v2.6.0...v2.7.0) (2026-12-22)


### Features

* **mock:** `lu mock --help` describes six commands and names the rest ([#205](https://github.com/samdion1994/Lucille/issues/205)) ([beb9600](https://github.com/samdion1994/Lucille/commit/beb96000e686d5125e9a4d82ae71ab9df671c7b7))
* **mock:** 18 lu mock MCP tools (11 new: lint, generate, dependencies, suites, mutate, report, carve, explain, setup check, app diff, screens); MCP surface version 6 ([#200](https://github.com/samdion1994/Lucille/issues/200)) ([f8eabe8](https://github.com/samdion1994/Lucille/commit/f8eabe895186d6c152ad1a11360b61dbfc7680ac))
* **mock:** DFSORT PD/ZD/FI/FL keys, SUM FIELDS=NONE, INREC/OUTREC BUILD, OUTFIL, JOINKEYS; IEBGENER GENERATE; relative GDG generations in job streams ([#200](https://github.com/samdion1994/Lucille/issues/200)) ([f8eabe8](https://github.com/samdion1994/Lucille/commit/f8eabe895186d6c152ad1a11360b61dbfc7680ac))
* **mock:** generated suites check more and fill less ([#207](https://github.com/samdion1994/Lucille/issues/207)) ([e3d5be2](https://github.com/samdion1994/Lucille/commit/e3d5be22718c7d1832c9c1f2d547a281c457dc37))
* **mock:** lu mock setup downloads GnuCOBOL 3.2 (Linux x64/arm64, Windows) ([#206](https://github.com/samdion1994/Lucille/issues/206)) ([c1ddcce](https://github.com/samdion1994/Lucille/commit/c1ddcce08f9822affa2dd375411f765292fdc0f5))
* **mock:** real persistent DB2 and IMS/DL/I in lu mock job and app ([#227](https://github.com/samdion1994/Lucille/issues/227)) ([23364b7](https://github.com/samdion1994/Lucille/commit/23364b7a56f5514dbbc08353fdabb38c9d18aafb))
* **mock:** run, generate and report run in process; branch coverage counts AT END, INVALID KEY, ON SIZE ERROR, inline PERFORM UNTIL and SEARCH ([#200](https://github.com/samdion1994/Lucille/issues/200)) ([f8eabe8](https://github.com/samdion1994/Lucille/commit/f8eabe895186d6c152ad1a11360b61dbfc7680ac))
* **mock:** test paragraphs two SECTIONs share; count arms that start on the ELSE line ([#208](https://github.com/samdion1994/Lucille/issues/208)) ([cc79913](https://github.com/samdion1994/Lucille/commit/cc799130352dad15ee759c869469361938752785))
* **scan:** say where a hanging scan is; run each preprocessor once per file ([#203](https://github.com/samdion1994/Lucille/issues/203)) ([#216](https://github.com/samdion1994/Lucille/issues/216)) ([68793a3](https://github.com/samdion1994/Lucille/commit/68793a3f013011d0b9d2f96cc0384f3f0a5ae3e4))


### Bug Fixes

* **cobol,core,scan:** add active bug-hunting suites and fix 6 uncovered bugs ([#221](https://github.com/samdion1994/Lucille/issues/221)) ([20e4d62](https://github.com/samdion1994/Lucille/commit/20e4d62fe3d3abc60caad82ffea46ea504042081))
* **cobol,mock,scan:** the 2026-12-17 bug hunt findings ([#218](https://github.com/samdion1994/Lucille/issues/218)) ([37c273c](https://github.com/samdion1994/Lucille/commit/37c273cf3852743b184666fb123b683c3bcc2491))
* **mock:** agent tools refuse values starting with "-" and pass no secrets to child processes ([#200](https://github.com/samdion1994/Lucille/issues/200)) ([f8eabe8](https://github.com/samdion1994/Lucille/commit/f8eabe895186d6c152ad1a11360b61dbfc7680ac))
* **mock:** harden boilerplate fidelity and fail-closed semantics guards ([#220](https://github.com/samdion1994/Lucille/issues/220)) ([e47e851](https://github.com/samdion1994/Lucille/commit/e47e8510e0fe5963c726f45650892585df1b491e))
* **mock:** harden runtime, emulators, splicer, analysis, DSL and engine (M1–M3) ([f8eabe8](https://github.com/samdion1994/Lucille/commit/f8eabe895186d6c152ad1a11360b61dbfc7680ac))
* **scan:** one program the results commands cannot finish no longer holds `lu scan` ([#217](https://github.com/samdion1994/Lucille/issues/217)) ([fb31a36](https://github.com/samdion1994/Lucille/commit/fb31a36c8513666e929ac829397e05dc83bacf70))


### Documentation

* import AGENTS.md in CLAUDE.md and drop subpackage CLAUDE.md stubs ([#226](https://github.com/samdion1994/Lucille/issues/226)) ([cf0e370](https://github.com/samdion1994/Lucille/commit/cf0e370f5ac4dd146be56493a6425ab520e91134))
* **mock:** mutation scores of generated suites on CardDemo ([#209](https://github.com/samdion1994/Lucille/issues/209)) ([ae4cc52](https://github.com/samdion1994/Lucille/commit/ae4cc52eaaa1618e9318f8c39264c28772f74fba))
* review and refresh documentation across repository ([#219](https://github.com/samdion1994/Lucille/issues/219)) ([8fd1cc6](https://github.com/samdion1994/Lucille/commit/8fd1cc6d73ee8d0597d740ffc55420acff09a053))
* standardize AGENTS.md, split OKF bundles, and extend okf_check ([#222](https://github.com/samdion1994/Lucille/issues/222)) ([d9fb0d9](https://github.com/samdion1994/Lucille/commit/d9fb0d93eb3ded4dfea2c9c33ab083546258f1aa))

## [2.6.0](https://github.com/samdion1994/Lucille/compare/v2.5.0...v2.6.0) (2026-12-15)


### Features

* **floorplan:** clearer data lineage graph with program and job step boxes and full screen ([#196](https://github.com/samdion1994/Lucille/issues/196)) ([550be48](https://github.com/samdion1994/Lucille/commit/550be4843c284159cd31ffe8fcf8f5ca5ed8d888))
* **floorplan:** show a Beta label beside Lucille in the sidebar ([#190](https://github.com/samdion1994/Lucille/issues/190)) ([cbb3062](https://github.com/samdion1994/Lucille/commit/cbb30625b980b4aa8120cc0d74b35cce328e3f3f))
* **scan,floorplan:** lu scan -v/--debug timing log; MFS preview names input fields ([#193](https://github.com/samdion1994/Lucille/issues/193)) ([0b45caf](https://github.com/samdion1994/Lucille/commit/0b45cafda753c16568607f94329bd88b84cfc0de))
* **scan:** tell IMS batch from transaction programs ([#189](https://github.com/samdion1994/Lucille/issues/189)) ([3fc6882](https://github.com/samdion1994/Lucille/commit/3fc68828bbd002bf2674b2975c2079bb68a17e81))


### Bug Fixes

* CodeRabbit's last review round on PR 192 ([#195](https://github.com/samdion1994/Lucille/issues/195)) ([0efb9bb](https://github.com/samdion1994/Lucille/commit/0efb9bb48b286b1cecf350a89b8cb5c3491966ce))
* **floorplan:** a waiting search never acts on a view drawn again ([#188](https://github.com/samdion1994/Lucille/issues/188)) ([e73ef5f](https://github.com/samdion1994/Lucille/commit/e73ef5fcc6064345e290dcb1168ba927e9e2891c))
* **scan,cobol,jcl:** templated JCL no longer hangs the scan; [preprocess] modules ([#197](https://github.com/samdion1994/Lucille/issues/197)) ([#198](https://github.com/samdion1994/Lucille/issues/198)) ([5ae1c22](https://github.com/samdion1994/Lucille/commit/5ae1c228c20311e5263e88a252cea51ec8775b2a))
* **scan:** a stopped fill marks its scan incomplete; redact the probe's log ([#184](https://github.com/samdion1994/Lucille/issues/184)) ([fa57c38](https://github.com/samdion1994/Lucille/commit/fa57c38c50f236057cf211e765de35da8aee990d))
* the 46 findings of the 2026-12-14 bug hunts ([#192](https://github.com/samdion1994/Lucille/issues/192)) ([2dcfb66](https://github.com/samdion1994/Lucille/commit/2dcfb66a9a069b68e3196ac41e84f5709d995f00))


### Performance Improvements

* **floorplan:** page the CRUD matrix and Data Lineage views ([#186](https://github.com/samdion1994/Lucille/issues/186)) ([8a4035c](https://github.com/samdion1994/Lucille/commit/8a4035cae04449cc01d15d55489822519c86c640))

## [2.5.0](https://github.com/samdion1994/Lucille/compare/v2.4.0...v2.5.0) (2026-12-14)


### Features

* **floorplan:** allow refreshing and auto-watching from UI ([#163](https://github.com/samdion1994/Lucille/issues/163)) ([1956825](https://github.com/samdion1994/Lucille/commit/1956825943ddbe2a3b4ac1e279b617435173ebba))
* **floorplan:** improve CRUD matrix layout, step grouping, dataset types, IDCAMS parsing, and DISP/CRUD hazard highlighting ([#164](https://github.com/samdion1994/Lucille/issues/164)) ([7555b48](https://github.com/samdion1994/Lucille/commit/7555b4892cc71d64ce2487bd0e4269010f03ceb1))
* **scan,floorplan:** add dataset & database dataflow relations and Data Lineage UI ([#165](https://github.com/samdion1994/Lucille/issues/165)) ([485ec60](https://github.com/samdion1994/Lucille/commit/485ec603256a60117bbc43225fc026b5e2ede817))
* **scan:** PostgreSQL scan database, merged with main and data lineage (replaces [#166](https://github.com/samdion1994/Lucille/issues/166)) ([#182](https://github.com/samdion1994/Lucille/issues/182)) ([5508c1a](https://github.com/samdion1994/Lucille/commit/5508c1a642f82ee5f3f290896bbec3987af0d328))


### Bug Fixes

* **cobol:** folder stamps take every regular file's role, .cpy included ([#161](https://github.com/samdion1994/Lucille/issues/161)) ([66ba081](https://github.com/samdion1994/Lucille/commit/66ba081ac069f3f3ddf9d3f414c25d0e692b1bb5))
* **cobol:** never cache a scan whose analyzer failed ([#183](https://github.com/samdion1994/Lucille/issues/183)) ([e2a0802](https://github.com/samdion1994/Lucille/commit/e2a0802e293382383edb9cdaf72916f9b7fd1283))
* CodeRabbit's last review of the bug hunt 1212 fixes ([#152](https://github.com/samdion1994/Lucille/issues/152)) ([#155](https://github.com/samdion1994/Lucille/issues/155)) ([0dfc2cd](https://github.com/samdion1994/Lucille/commit/0dfc2cd9a1d76bf1fe758ffaf06e7605b4783096))
* findings of the 2026-12-13 bug hunts ([#154](https://github.com/samdion1994/Lucille/issues/154)) ([672e551](https://github.com/samdion1994/Lucille/commit/672e5516b3ed7b7cb5514d7697f884020262a5f0))
* **floorplan,cobol,mock:** CodeRabbit findings on refresh, watcher, CRLF sniffing and REPLACE periods ([#180](https://github.com/samdion1994/Lucille/issues/180)) ([30daed1](https://github.com/samdion1994/Lucille/commit/30daed13b7a142f39e87805c7a37285c51b5536b))
* **mock,cobol:** resolve CardDemo coverage, MQ, IS INITIAL, trace-drift, and perf gaps ([#162](https://github.com/samdion1994/Lucille/issues/162)) ([8f71b96](https://github.com/samdion1994/Lucille/commit/8f71b96ddc5dd476b0af16a30bbd3a9093318054))
* resolve the 48 findings of the 2026-12-12 bug hunts ([#152](https://github.com/samdion1994/Lucille/issues/152)) ([1d93b1f](https://github.com/samdion1994/Lucille/commit/1d93b1f4579194412f1ea1dd35a15a19a3755375))
* stop cleanly on Ctrl+C, SIGTERM and SIGHUP; one scan per database ([#179](https://github.com/samdion1994/Lucille/issues/179)) ([c844342](https://github.com/samdion1994/Lucille/commit/c8443424bcf3b12c5a4879249512361158b0a271))


### Performance Improvements

* **scan:** cut lu scan time by 40-84% on full and incremental scans ([#150](https://github.com/samdion1994/Lucille/issues/150)) ([bb9b7fa](https://github.com/samdion1994/Lucille/commit/bb9b7fa67c827e1d8e5c2ce469fd2df1cbcb3cf0))
* **scan:** halve a clean scan of 5,000 programs and remove SQLite bottlenecks ([#181](https://github.com/samdion1994/Lucille/issues/181)) ([f5060c3](https://github.com/samdion1994/Lucille/commit/f5060c374dabd4981cfe967a8d6b9f21b1d22f91))
* **workspace:** stamp folders by their names, not their mtime ([#156](https://github.com/samdion1994/Lucille/issues/156)) ([d48cd9f](https://github.com/samdion1994/Lucille/commit/d48cd9f06fdb7127612a953d27f295b59eddfe2f))

## [2.4.0](https://github.com/samdion1994/Lucille/compare/v2.3.1...v2.4.0) (2026-12-11)


### Features

* **scan:** lu metrics lists the programs no entry point reaches ([#148](https://github.com/samdion1994/Lucille/issues/148)) ([11575fa](https://github.com/samdion1994/Lucille/commit/11575fa6a174d3f8e1ef95388ac0ff246415aa18))


### Bug Fixes

* **floorplan:** a PROC a job runs is not a dataset writer or reader on its own ([#147](https://github.com/samdion1994/Lucille/issues/147)) ([47ab347](https://github.com/samdion1994/Lucille/commit/47ab347ab63896bca526336d5e2a81d5d13ff3b3))

## [2.3.1](https://github.com/samdion1994/Lucille/compare/v2.3.0...v2.3.1) (2026-12-11)


### Bug Fixes

* resolve 137 bugs from 2026-12-10 full-repo bug hunt ([#144](https://github.com/samdion1994/Lucille/issues/144)) ([02f124d](https://github.com/samdion1994/Lucille/commit/02f124d252861496296d7f7ee0e3731898cb8da2))
* the findings of the second batch of 2026-12-09 bug hunts ([#142](https://github.com/samdion1994/Lucille/issues/142)) ([f84e083](https://github.com/samdion1994/Lucille/commit/f84e0839aa4963583597814de18ab5c9cd4ec022))

## [2.3.0](https://github.com/samdion1994/Lucille/compare/v2.2.0...v2.3.0) (2026-12-09)


### Features

* **floorplan:** 3270 BMS screen preview, row quick actions, and Stitch header layout fixes ([#126](https://github.com/samdion1994/Lucille/issues/126)) ([d23ebf5](https://github.com/samdion1994/Lucille/commit/d23ebf504d2c067a8cad888d272aeb71145a1074))
* **floorplan:** CRUD matrix and impact of a change ([#122](https://github.com/samdion1994/Lucille/issues/122)) ([3cd0c09](https://github.com/samdion1994/Lucille/commit/3cd0c09e6a6cce2d63199c3199adb7201a4683d1))
* **floorplan:** import Stitch minimalist UI and Catppuccin Frappé shell ([#116](https://github.com/samdion1994/Lucille/issues/116)) ([c6bd460](https://github.com/samdion1994/Lucille/commit/c6bd4601d94b696036bc30f4de98329dfc02de6d))
* **floorplan:** show a job's DISP on a dataset instead of CRUD letters ([#135](https://github.com/samdion1994/Lucille/issues/135)) ([3f3c1d9](https://github.com/samdion1994/Lucille/commit/3f3c1d9599efff640bde6c055d285462e8706fe1))
* **mcp:** run_command offers every lu command over MCP ([#131](https://github.com/samdion1994/Lucille/issues/131)) ([a36c9a0](https://github.com/samdion1994/Lucille/commit/a36c9a0c83ddf615134f3084ce0d0ebec21ff93a))
* **mcp:** scan database tools, a read-only run_command, no lock for child runs ([#132](https://github.com/samdion1994/Lucille/issues/132)) ([d17ea17](https://github.com/samdion1994/Lucille/commit/d17ea173fec62f3e38c9343b61a6e5ff7b712bfc))
* **mock,cobol:** DFHVALUE/REPORTING mock support, fixture-to-.cut emission, schemas/codecs, data conversion, and PII masking ([#81](https://github.com/samdion1994/Lucille/issues/81)) ([d618d64](https://github.com/samdion1994/Lucille/commit/d618d64f4c5c3e31102f32d32ddab5f0721c854d))
* **mock,scan:** phase 1 truthful data, key-linked app inputs, and semantic diffs ([#86](https://github.com/samdion1994/Lucille/issues/86)) ([13a9085](https://github.com/samdion1994/Lucille/commit/13a9085a454947675f5433cf328fa8889083bce2))
* **mock:** a screens scenario reads the files lu testdata wrote ([#113](https://github.com/samdion1994/Lucille/issues/113)) ([6cd4d1e](https://github.com/samdion1994/Lucille/commit/6cd4d1ee385e0207109f24efdf815dde4422a628))
* **mock:** CardDemo's online screens run end to end, and the CICS fixes they needed ([#114](https://github.com/samdion1994/Lucille/issues/114)) ([323d3a9](https://github.com/samdion1994/Lucille/commit/323d3a9d4c0f4af63621dd33a58a4e17882a36b2))
* **mock:** emulate EXEC CICS LINK and backout in lu mock screens ([#125](https://github.com/samdion1994/Lucille/issues/125)) ([85eaed0](https://github.com/samdion1994/Lucille/commit/85eaed04d026e8de455c8b74223c8f8a18ea4ca9))
* **mock:** generated tests for CICS programs check what the screen sends back ([#104](https://github.com/samdion1994/Lucille/issues/104)) ([ee91430](https://github.com/samdion1994/Lucille/commit/ee914305597f8d4d4a3e7ee1ea4fd5de6ee56bc9))
* **mock:** lu mock screens runs CICS programs screen to screen ([#111](https://github.com/samdion1994/Lucille/issues/111)) ([6ded12f](https://github.com/samdion1994/Lucille/commit/6ded12f0fcee1119999837ce671398342d652983))
* **mock:** run CICS programs that CALL a subprogram in lu mock screens ([#119](https://github.com/samdion1994/Lucille/issues/119)) ([49f2aa7](https://github.com/samdion1994/Lucille/commit/49f2aa783c908eb1d856012543d82ee53c26c123))
* **mock:** run IMS transactions behind MFS screens in lu mock screens ([#129](https://github.com/samdion1994/Lucille/issues/129)) ([36401bb](https://github.com/samdion1994/Lucille/commit/36401bb7190b45c83a173aa6e797fa1ca85cf2a6))
* **mock:** serve alternate index paths from testdata and save what a scenario wrote ([#120](https://github.com/samdion1994/Lucille/issues/120)) ([3b2f5b5](https://github.com/samdion1994/Lucille/commit/3b2f5b5f14a741c29fb1de7470c5c65b08b804eb))
* optimize AI hooks, Windows init/diff speed, and add Hydrogen scale charts ([#74](https://github.com/samdion1994/Lucille/issues/74)) ([735d7bb](https://github.com/samdion1994/Lucille/commit/735d7bbcf9b88dac36f21d610c64961b899f5c26))
* put everything lucille generates in a checkout under .lucille/ ([#141](https://github.com/samdion1994/Lucille/issues/141)) ([f020870](https://github.com/samdion1994/Lucille/commit/f0208701b600bd8068d52f1df5d12a5b3e8287f8))
* **scan,cobol:** declare site wrapper programs in lucille.toml ([#85](https://github.com/samdion1994/Lucille/issues/85)) ([2a994e4](https://github.com/samdion1994/Lucille/commit/2a994e4cbf268008d669210678864d2e6363fc69))
* **scan,floorplan:** identify GDGs in the scan database and on the floorplan ([#136](https://github.com/samdion1994/Lucille/issues/136)) ([fe00936](https://github.com/samdion1994/Lucille/commit/fe0093612501c6358cdc3509a6bfb6cc0e35a869))
* **scan:** store CICS screens and next transactions ([#123](https://github.com/samdion1994/Lucille/issues/123)) ([f9fdddc](https://github.com/samdion1994/Lucille/commit/f9fdddc89c319d9cbda880469adcc6cc59b8561a))
* **scan:** store lint findings and unused code in the scan database ([#124](https://github.com/samdion1994/Lucille/issues/124)) ([4e252fb](https://github.com/samdion1994/Lucille/commit/4e252fb1723902943e32a7fb1760e2b5aee5dab9))
* **site:** add low-hanging fruit migration candidate demo ([#71](https://github.com/samdion1994/Lucille/issues/71)) ([53f5e8d](https://github.com/samdion1994/Lucille/commit/53f5e8d0bef94f023afcb4f03a8fd5f82521ae52))
* **testdata:** link keys through CICS RIDFLD and give digits to fields moved to numeric items ([#115](https://github.com/samdion1994/Lucille/issues/115)) ([ef8984a](https://github.com/samdion1994/Lucille/commit/ef8984a2ac23078aa032aacbd467bbaf23f61f1b))


### Bug Fixes

* **cobol,mock:** fix cut_emitter field_equals/status quoting and optimize fixture generation ([#93](https://github.com/samdion1994/Lucille/issues/93)) ([4521f8b](https://github.com/samdion1994/Lucille/commit/4521f8b494a964ae62c64be2419c688f1013af5a))
* **cobol:** an arm ending with EXEC CICS RETURN, XCTL or ABEND ends the run ([#112](https://github.com/samdion1994/Lucille/issues/112)) ([fe54d8f](https://github.com/samdion1994/Lucille/commit/fe54d8fba81b94f9707bfa5af7794469a1a929de))
* dataset read/write direction, composite test-data keys, control-card datasets and lu ask routing ([#73](https://github.com/samdion1994/Lucille/issues/73)) ([89b61f7](https://github.com/samdion1994/Lucille/commit/89b61f719bed5a515ae1d050fef7a8ac6d64d436))
* **floorplan:** online/batch split, DB2 schemas, loaded VSAM writers, shared-data counts ([#121](https://github.com/samdion1994/Lucille/issues/121)) ([48d643f](https://github.com/samdion1994/Lucille/commit/48d643fe0f971ba15220a5a095ec9263150be479))
* **floorplan:** second CodeRabbit round on PR 116 ([#118](https://github.com/samdion1994/Lucille/issues/118)) ([5e6bebc](https://github.com/samdion1994/Lucille/commit/5e6bebcbc9233f99623c0d1562e01ada8da84e40))
* **init:** lu init works in a checkout with no COBOL ([#134](https://github.com/samdion1994/Lucille/issues/134)) ([4c12b73](https://github.com/samdion1994/Lucille/commit/4c12b73138fa3fbd551f2d4089c71ee2228b7cd8))
* **jcl:** parse_disposition reads a DISP string padded with spaces ([#108](https://github.com/samdion1994/Lucille/issues/108)) ([fef0bc8](https://github.com/samdion1994/Lucille/commit/fef0bc86793c0efd96bbeec7a57cff94031d5dbe))
* **mock:** compute USE REAL SQL arithmetic exactly, inside a statement too ([#103](https://github.com/samdion1994/Lucille/issues/103)) ([848441b](https://github.com/samdion1994/Lucille/commit/848441b89a65c2836908fd924b67fbe8c9cec6bb))
* **mock:** generated CICS tests fill the COMMAREA and stop failing on arrival ([#107](https://github.com/samdion1994/Lucille/issues/107)) ([04ab6fc](https://github.com/samdion1994/Lucille/commit/04ab6fc788b6454956cbdd946f3a66e0e5d9d92a))
* **mock:** IMS screens review round 3 ([#130](https://github.com/samdion1994/Lucille/issues/130)) ([0b04c42](https://github.com/samdion1994/Lucille/commit/0b04c4296d24ef6aea24c2b99216f385c01eda8f))
* **mock:** read whole-number text up to the 64-bit range as an integer in exact SQL arithmetic ([#105](https://github.com/samdion1994/Lucille/issues/105)) ([e9e3837](https://github.com/samdion1994/Lucille/commit/e9e383713031a4266a46c901a101c4e4c6121fc8))
* resolve security, COBOL, JCL, PL/I, ASM, defs, mock, scan, and workspace audit bugs ([#78](https://github.com/samdion1994/Lucille/issues/78)) ([0e6b9b3](https://github.com/samdion1994/Lucille/commit/0e6b9b376a15b5c8535cbae00f9f7b97d7ad79f9))
* resolve security, COBOL, JCL, PL/I, defs, mock, core, and workspace audit bugs ([#80](https://github.com/samdion1994/Lucille/issues/80)) ([469bb4d](https://github.com/samdion1994/Lucille/commit/469bb4d4995751e633ff4a1c6d687e09789f8fe0))
* resolve security, parser, analysis, mock, and workspace audit bugs ([#75](https://github.com/samdion1994/Lucille/issues/75)) ([29a2c17](https://github.com/samdion1994/Lucille/commit/29a2c17713aba953ad382bfe30affa82da4924de))
* **scan,floorplan:** a DD with no DISP is a scratch create, not a read ([#137](https://github.com/samdion1994/Lucille/issues/137)) ([2b2aef6](https://github.com/samdion1994/Lucille/commit/2b2aef6a0f8c79785781b4edffb63afd5d80dda0))
* **scan,floorplan:** PROC overrides that did not expand, and batch handoffs that follow lineage ([#139](https://github.com/samdion1994/Lucille/issues/139)) ([e08291a](https://github.com/samdion1994/Lucille/commit/e08291a77bd12ed1d3a718626ba566a057e6f3a9))
* **scan:** populate data_items and field_flows on fresh auto-scan ([#79](https://github.com/samdion1994/Lucille/issues/79)) ([2f99d47](https://github.com/samdion1994/Lucille/commit/2f99d4790b6281505e0274d6d0b9c58fe97fbdba))
* the 51 findings of the 2026-12-07 bug hunt ([#133](https://github.com/samdion1994/Lucille/issues/133)) ([f75145b](https://github.com/samdion1994/Lucille/commit/f75145b8d77c8a4d7bbcf1b5bb51602a1aed11b1))
* the findings of the 2026-12-08 bug hunts ([#138](https://github.com/samdion1994/Lucille/issues/138)) ([48066be](https://github.com/samdion1994/Lucille/commit/48066be1d9446128b242e65eba40e83cf7e09265))
* the findings of the 2026-12-09 bug hunts ([#140](https://github.com/samdion1994/Lucille/issues/140)) ([4a8deef](https://github.com/samdion1994/Lucille/commit/4a8deefc2f87291904d8226f9619a0ab753079a9))
* the seven open bug-finder issues (SQL emulator decimals and defaults, convert, generated tests, wrappers) ([#101](https://github.com/samdion1994/Lucille/issues/101)) ([8cec224](https://github.com/samdion1994/Lucille/commit/8cec2248b4c33e2bf643ad2782808875e50bd690))


### Documentation

* add inferred cost panel to Hydrogen scale benchmark charts ([#76](https://github.com/samdion1994/Lucille/issues/76)) ([ee3f2fd](https://github.com/samdion1994/Lucille/commit/ee3f2fd7b51184e9056bdf9828ce330bbe961d9f))
* bring CLAUDE.md files and OKF pages up to date ([#84](https://github.com/samdion1994/Lucille/issues/84)) ([ef9dca2](https://github.com/samdion1994/Lucille/commit/ef9dca282f0c89aa8375532f6815edaaf6a76cc4))
* document lu scan SQLite database and link from README ([408420b](https://github.com/samdion1994/Lucille/commit/408420b09cf01a38d452bc0a09fd945b0196727c))
* remove remaining dual/commercial licensing mentions ([a2479d4](https://github.com/samdion1994/Lucille/commit/a2479d4bd6a0bf8b2e526ca89a5d00972d3373f7))

## [2.2.0](https://github.com/samdion1994/Lucille/compare/v2.1.0...v2.2.0) (2026-11-30)


### Features

* **release:** add 1280x640 social preview image and Nuitka standalone binary release workflow ([#64](https://github.com/samdion1994/Lucille/issues/64)) ([fb08501](https://github.com/samdion1994/Lucille/commit/fb085010e86a907b31ca6472babb647490cb37a3))
* **workspace:** lu testdata generates upload-ready input files, with the use case ([#54](https://github.com/samdion1994/Lucille/issues/54)) ([41c8ddf](https://github.com/samdion1994/Lucille/commit/41c8ddfb10f8fe00db153c6232cd724099a198c4))
* **workspace:** lu testdata states its code page (IBM-037) and names characters that differ on others ([#56](https://github.com/samdion1994/Lucille/issues/56)) ([c85ce23](https://github.com/samdion1994/Lucille/commit/c85ce23e8154c9b469be2e75ab5ad2a3cc29e7a3))


### Bug Fixes

* **mock:** say what to install when there is no GnuCOBOL, and find the Windows all-in-one install ([#58](https://github.com/samdion1994/Lucille/issues/58)) ([42fe326](https://github.com/samdion1994/Lucille/commit/42fe32673ae37384183a4efd4de13b59d1f9d883))

## [2.1.0](https://github.com/samdion1994/Lucille/compare/v2.0.0...v2.1.0) (2026-11-30)


### Features

* **aibench:** add a raw-vs-lucille agent benchmark harness ([#14](https://github.com/samdion1994/Lucille/issues/14)) ([08f5400](https://github.com/samdion1994/Lucille/commit/08f5400a1b8f3b3e018c1e5ea145b5445d464508))
* answer repeat questions from stored facts instead of re-parsing ([#24](https://github.com/samdion1994/Lucille/issues/24)) ([39d035b](https://github.com/samdion1994/Lucille/commit/39d035b87ecbe09fd95312ff5a19e049d2ac3744))
* **cli:** retire the commands another command covers, keep them as hidden aliases ([#22](https://github.com/samdion1994/Lucille/issues/22)) ([00ea926](https://github.com/samdion1994/Lucille/commit/00ea9264e5d9cfd1f5fa1535cae47165bd310df2))
* **init:** add the Claude Code hooks to .claude/settings.json by default ([#19](https://github.com/samdion1994/Lucille/issues/19)) ([eb201fb](https://github.com/samdion1994/Lucille/commit/eb201fb6e765e4a6a412d16cf24a72b4716f359d))
* **mock:** trace a whole app run, show the lines that ran on the source, run on real mainframe data ([#44](https://github.com/samdion1994/Lucille/issues/44)) ([49c2708](https://github.com/samdion1994/Lucille/commit/49c2708a77fddd659bdc5f23f01fddc49478c195))
* **scan:** keep each program's facts in the scan database as JSON ([#28](https://github.com/samdion1994/Lucille/issues/28)) ([8da579e](https://github.com/samdion1994/Lucille/commit/8da579e2691c7532329c9e61263ab4ed20958ecf))
* **scan:** keep field-flow reports and statements in the scan database as JSON ([#29](https://github.com/samdion1994/Lucille/issues/29)) ([74d4c94](https://github.com/samdion1994/Lucille/commit/74d4c946b3ef7ff17bf29abdf15394b9e71a3b01))
* **scan:** store each program's analysis results in the scan database ([#27](https://github.com/samdion1994/Lucille/issues/27)) ([cb94e7f](https://github.com/samdion1994/Lucille/commit/cb94e7f4bb097ed04a80046e76b09454c3bfed0b))
* **scan:** store metrics in the scan database and add `lu metrics` ([#25](https://github.com/samdion1994/Lucille/issues/25)) ([0bf5acf](https://github.com/samdion1994/Lucille/commit/0bf5acf7214caa5151cf8ae13d8319f5d550fcb7))
* **workspace:** change-scope --to answers the whole what-if, and lu ask passes the new size ([#46](https://github.com/samdion1994/Lucille/issues/46)) ([9fcf07c](https://github.com/samdion1994/Lucille/commit/9fcf07c57a53b33097e825f124d4de01ee82f98a))
* **workspace:** lu docs draws diagrams, cross-references data and copybooks; CardDemo example in the README ([#40](https://github.com/samdion1994/Lucille/issues/40)) ([b120ad6](https://github.com/samdion1994/Lucille/commit/b120ad62a99d1ed04e0b5bb2d52eb76370649f72))
* **workspace:** lu docs shows a launcher step as one row; JOBLIB names take the SET symbols ([#43](https://github.com/samdion1994/Lucille/issues/43)) ([8642531](https://github.com/samdion1994/Lucille/commit/8642531d1129dff14dbb0f635cc47826e60a7907))
* **workspace:** lu docs writes a Markdown page per program and job from the scan database ([#38](https://github.com/samdion1994/Lucille/issues/38)) ([092d169](https://github.com/samdion1994/Lucille/commit/092d169e8b17f801c7a1f789a0cb667b983c1ef5))


### Bug Fixes

* agent-facing command names, legacy init blocks, JCL corpus paths ([#15](https://github.com/samdion1994/Lucille/issues/15)) ([7c68f14](https://github.com/samdion1994/Lucille/commit/7c68f142667795133567f2781db4a6de00333e7a))
* **cobol:** reach follows a field named in the record a file is READ INTO ([#50](https://github.com/samdion1994/Lucille/issues/50)) ([b4ce8dc](https://github.com/samdion1994/Lucille/commit/b4ce8dc28eea2ea99cb4fac066fcca4237461059))
* improve COBOL/JCL analysis accuracy and AI agent ergonomics ([#17](https://github.com/samdion1994/Lucille/issues/17)) ([d61540c](https://github.com/samdion1994/Lucille/commit/d61540c11beca7eb62ccf51950ece9b632a3c55a))
* **jcl:** lineage names the IDCAMS command instead of a made-up DISP=IDCAMS ([#52](https://github.com/samdion1994/Lucille/issues/52)) ([4c62b28](https://github.com/samdion1994/Lucille/commit/4c62b284dd37bf3f85dd9b232fa09625a5ebc87c))
* **mock:** app diff lists a dataset by how the run leaves it ([#18](https://github.com/samdion1994/Lucille/issues/18)) ([d8e26f7](https://github.com/samdion1994/Lucille/commit/d8e26f7767fd55256e08f4097629952a67acfe3b))
* **mock:** find the C compiler when COB_CC is a path with a space ([#26](https://github.com/samdion1994/Lucille/issues/26)) ([9731ee1](https://github.com/samdion1994/Lucille/commit/9731ee119e49d5c715dacf3584f98446a3447dda))
* **mock:** whole-app run passes the JCL PARM, reads alternate-index paths, does SORT INCLUDE, shows called programs ([#47](https://github.com/samdion1994/Lucille/issues/47)) ([a14f276](https://github.com/samdion1994/Lucille/commit/a14f2762ba1b9a9c2416d447af2ef9b09b331b29))
* **skills:** cobol-test ran a command that does not exist ([#21](https://github.com/samdion1994/Lucille/issues/21)) ([8c4cb1c](https://github.com/samdion1994/Lucille/commit/8c4cb1c9441a3f991a97ae6a8eab3afd5e488439))
* **workspace:** lu docs lists the steps of a PROC call where the job calls it ([#42](https://github.com/samdion1994/Lucille/issues/42)) ([ac81ed9](https://github.com/samdion1994/Lucille/commit/ac81ed9917759e8362d498b240c4b8055700c9aa))


### Performance Improvements

* answer at scale from what the question reaches ([#31](https://github.com/samdion1994/Lucille/issues/31)) ([04ca22d](https://github.com/samdion1994/Lucille/commit/04ca22db505cb46ee285b2cf7be12fad926c1bb8))
* **cobol:** reach parses only the programs the flow gets to ([#32](https://github.com/samdion1994/Lucille/issues/32)) ([a1f85a9](https://github.com/samdion1994/Lucille/commit/a1f85a9b7fd48f42c9e0cecb88c304c504f5ab63))
* **mcp:** value_reach parses only the programs the flow gets to ([#33](https://github.com/samdion1994/Lucille/issues/33)) ([521a09c](https://github.com/samdion1994/Lucille/commit/521a09c7ca8d88bddb972d37271fe318a1f1cf5a))
* **scan:** the call-graph pass reads the parts the facts pass kept ([#30](https://github.com/samdion1994/Lucille/issues/30)) ([1865e49](https://github.com/samdion1994/Lucille/commit/1865e493ebd989171a3278ee5ff493e45d55f4f9))


### Documentation

* add CI usage guide and update command docs ([26e3efd](https://github.com/samdion1994/Lucille/commit/26e3efd78951dd1108133e0d12120feb5477f62c))
* benchmark numbers measured on Lucille ([#16](https://github.com/samdion1994/Lucille/issues/16)) ([e520433](https://github.com/samdion1994/Lucille/commit/e520433636c727230e13c7716b3316f41662eb38))
* **okf:** drop the links to the design notes removed on 2026-11-27 ([#23](https://github.com/samdion1994/Lucille/issues/23)) ([51b4cc5](https://github.com/samdion1994/Lucille/commit/51b4cc51f0ee73fa60d3800d8fd883b918aa7e27))
* **readme:** drop "What you can ask it"; its three other questions become use cases ([#53](https://github.com/samdion1994/Lucille/issues/53)) ([4414668](https://github.com/samdion1994/Lucille/commit/4414668a9a12cbbfb3f522bd73f9d1fbe236b18f))
* record the plain lu init screen, summarize the benchmark and the skills in the README ([#20](https://github.com/samdion1994/Lucille/issues/20)) ([d741e0e](https://github.com/samdion1994/Lucille/commit/d741e0e5b869ff5386d7657612f8cb3e35384f51))
* replace trivial COBOL analyzer examples with inputs that show real findings ([8579787](https://github.com/samdion1994/Lucille/commit/85797874545ef2ac0e873ffe77b1ab82841d415c))
* say what setup the benchmark's Lucille side had ([#37](https://github.com/samdion1994/Lucille/issues/37)) ([6015f03](https://github.com/samdion1994/Lucille/commit/6015f03c208eb35ba9ed833d0d9c007854b47a83))
* **skills:** one shape and one set of names across the five skills ([#51](https://github.com/samdion1994/Lucille/issues/51)) ([bf4a5ca](https://github.com/samdion1994/Lucille/commit/bf4a5ca7689e0a3de9918a7c09046a259f6dfabc))
* the README benchmark is the chart, and the chart names the model ([#36](https://github.com/samdion1994/Lucille/issues/36)) ([a3bf298](https://github.com/samdion1994/Lucille/commit/a3bf298f13991029a9ffdd830b4405d810344979))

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
