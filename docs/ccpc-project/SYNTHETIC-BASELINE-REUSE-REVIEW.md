# Hosted synthetic baseline reuse review

Status: **review design only; not a cache contract or deployment procedure.**  
Scope: GitHub-hosted disposable Phase 3 review, no DEVELOPMENT/PRODUCTION or production data.

## Actual evidence

- Source inventory: deployment PR47 commit 6707c5df6bc69c3b4af2e19545a4d1af8c472bc4, [native run 49078012577](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/49078012577), job 150966965637.
- Exact Frappe 988e54f3c4c291e2077a83809663f123731abe76 and ERPNext 4048fb70e14d1843956fcdabb7c3cca75a1cbcdd; pre-wizard site.
- Actual 737 base tables, 5 native sequence definitions, 76 nonempty base tables, 21162 total rows in the observed source. Counts are observed at one run, not universal expected constants.
- Current accepted rehearsal restores 13 tables (11 populated and 2 empty), 16,251 rows, without copying source auth/users/sessions. Actual separate DB credential isolation, denied cross-source/server reads, rollback and revocation PASS. Full nine-service lifecycle PASS on the original fixture, not on a fully restored site.
- Native standard-account bootstrap **PASS** at 7e59997967a6192b37757f0fc5bbc0e5f33fa9a1, [native run 49079613406](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/49079613406), job 150971408620. Private bench logs/sites correction resolved installer import failure; fresh native Administrator/Guest, password and role checks, old/wrong password rejection, original schema/count preservation, restored metadata equality, no copied auth/session rows and DB credential revocation verified. Full original-fixture Docker lifecycle and exact image-cache hit also passed. Do not treat the reconstructed app registry as proof of installed app/patch completeness.
- Selected-fixture rehearsal **PASS** at e5180e86094bf21e42159dda49ad02af92c4c08c, [native run 49080403201](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/49080403201), job 150973884251: native notification types, Incoterms, operations, role profiles and profile-role links, repeat-count checks and all seven source/target functional projections including workflow states/actions. No additional source data exports, no Patch Log markers, no cache publication. Full original-fixture Docker lifecycle and image-cache hit also passed.
- Scheduler-definition rehearsal at 8e66e9b85d7a1da2f7fe32b65dc5b3748df270bd: native insert_events registration from pinned hooks on empty target, exact hook coverage and seven-field definition comparison against independent fresh install, repeat values stable, scheduler disabled, RQ queue list counts unchanged and no execution logs; no schema reload, copied schedule rows or patch markers. Native49081019309/job150975824582 FAILED at scheduler registration preflight AttributeError line115 (hooks.items()); earlier native accounts/fixtures and 13-table restore PASS. Pinned Frappe get_hooks returns a list on absent hook and caches app_hooks; stale pre-registry cache is a likely cause, not yet proven. Correction 6016d8a8e42b2ca812d17222f8b38d1179f65124 clears private request/app_hooks caches, validates installed apps on bench and compares combined hooks against native merge of both app-specific hook mappings. No acceptance relaxation. **PASS** at 6016d8a8e42b2ca812d17222f8b38d1179f65124, native49081661032/job150977837268: all 82 definitions match fresh install, repeat values stable and no queued/logged execution; prior seven fixture projections, credentials, original-fixture Docker lifecycle and image reuse also PASS.
- Selected settings rehearsal **PASS** at 63cf7414c7d096502857410a67262a9f4f60e2e7, native49082467278/job150980355917: native success actions, pegged currency definitions, Company session default and ERPNext app name. Four exact functional projections versus fresh installation, repeat only idempotent subset, unchanged scheduler definitions/queue counts, zero patch/session/email rows. Original-fixture Docker lifecycle and image reuse also PASS.
- Native portal menu and read-only patch declaration oracle **PASS** at 10767302ce53c7811264fbebb81f1dc98e169552, native49090204764/job151004744189: 13 portal records, exact functional ordering and repeat stability; all 771 declared patches matched fresh-install Patch Log by count/digest with no skipped source markers or target markers. Declaration coverage only, not execution, migration correctness or target patch completion. Original-fixture Docker lifecycle and image reuse PASS.
- Next standard Page/Report registration at 2465b7e8b591256d68d07a903b644b9d49ab3ebf (initial implementation d1afeb4c1e6958dae0a3b05460b9bf207c100526, corrected during source review for actual pinned field names and SQL identifier quoting): enumerate tracked exact-source JSON, reject nonstandard/duplicate documents, native non-forced import into empty target; expected 15 pages and 193 reports, repeat skips, five functional hash projections (page/report fields, role assignments, report filters and doctype links). No report execution, no schema sync, no source DB export or patch markers. Runtime acceptance pending. CCPC native background processing review 49090791882 pending; CCPC background processing review 49090791881 pending. Native49090791882/job151007340262: native 15 Page/193 Report import and repeat skips PASS (CCPC_STANDARD_DOCUMENTS_PASS), prior accounts/settings/scheduler/portal/patch checks PASS, SQL oracle FAILED 1054 because page_html is a Section Break not a physical column. Correction c55f337fa477814118c0f782666e8604d5626dde, verified blob 90881981c97fe026d02390f841f7c7a0ef3c25b4 removes only the layout field and validates every required projection column against both physical schemas, no silent omission. **FULL PASS** corrected native49107655242/job151059880574: five functional page/report/role/filter/link projections, native repeat skips, 15 pages and 193 reports, exact 13-table/16251-row restore (7.95s limited restore), credential revocation, original-fixture full Docker lifecycle and immutable image reuse. Background49107655232 SUCCESS.
- Next standard print format/style rehearsal at 6b364eee6c6e34aebdb4376a4ed32fe5dbb7e269: native non-forced registration from tracked pinned JSON, expected 43 formats and 4 styles, standard flags and exact name inventories, repeat skips, explicit physical-column validated functional hashes including template and printer-command text, no rendering/printing or attachment access. No target file records, queue changes, patch markers, copied source rows or cache publication. Runtime acceptance pending. CCPC background processing review 49122355618 in_progress; CCPC native background processing review 49122355667 in_progress. Native49122355667/job151106307011 FAILED at standard print source preflight after all seven earlier bootstrap markers passed; background49122355618 SUCCESS. Exact pinned ERPNext tree has 44 print-format JSON files for 43 records: Accounts and Selling both define POS Invoice, timestamps 2020-04-29 16:35:07.043058 and 2021-04-15 15:23:28.867135, disabled=0 in both. Pinned modules.txt orders Accounts before Selling; native import_file_by_path compares modified timestamps and preserves disabled on replacement. Correction cd6a484bfad1cea5a2fefaf4d155258408dac89f/blob 45ec7220168eed5cc3dc72099a339ef13d248564 allows only this exact pair, checks source order/module/timestamp/disabled, 48 files and 43/4 unique records, native Selling winner and repeat skips; all other duplicates rejected and physical-column validated functional oracle unchanged. Corrected native49123314744 and background49123314752 in progress at observation; no print acceptance yet. No cache publication or live changes. Follow-up native49123314744/job151109337574 FAILED at print source preflight after all seven prior markers; background49123314752 SUCCESS. Complete pinned-source review of all 44 ERPNext print-format JSONs plus four Frappe styles found a second exact exception: Regional IRS 1099 Form (Supplier, modified 2021-01-19 07:25:16.333666, disabled=0) is shipped with standard=No. Native model sync loads it regardless of flag. Thus 42 unique standard formats plus one shipped nonstandard format, four standard styles, 48 files total including exact POS duplicate. Correction 7b544f728e2657b031847278c6d7f33a81d8a9e2/blob 1d9ef5424fe967ebee2763e91a8b5035607bd37e permits only this exact regional declaration, verifies native stored flag No, retains prior duplicate and functional-oracle guards, and adds bounded non-secret preflight stage labels. Native acceptance pending; no cache publication or live changes. Actual corrected native49175360605/job151275502619 FULL SUCCESS at 7b544f7: 43 shipped Print Formats (42 standard plus IRS 1099 flag No), four Print Styles, exact native POS Invoice winner and repeat skips, both functional hashes, seven previous initialization stages, 13-table/16251-row restore (8.09s limited restore), credential revocation, original-site nine-service Docker lifecycle and immutable image reuse PASS; background49175360594 SUCCESS. No print rendering. Next draft PR47 c0ef09691149d401f94b8b8069fa5f94e60f0a0f/blob 91606d7035dc1feeed9c147d55b580b5660728c1 adds native non-forced reconstruction from tracked pinned sources for 3 chart sources,49 charts,50 cards,9 dashboards,19 workspaces; checks 608 populated child records across seven tables (2/44/30/13/473/31/15), empty quick-list/custom-block targets, exact names, repeat skips, physical-column validated functional hashes including child order/relationships and Has Role. No chart calculations/report execution, personal workspace, copied source rows or cache publication. Native desk acceptance pending. CCPC native background processing review 49176431157 in_progress; CCPC background processing review 49176431162 in_progress. Actual native49176431157/job151278910901 FULL SUCCESS at c0ef096: 130 main dashboard/workspace records,608 populated child rows, all 14 parent/child/role functional projections, repeat skips, prior print and initialization stages, 13-table/16251-row restore (8.18s limited restore), credential revocation, original-site nine-service Docker lifecycle and immutable image reuse PASS; background49176431162 SUCCESS. No chart calculations or browser rendering. Next draft PR47 f4a1b4ddbe8fb7e389714f89624034b23ad1762c/blob 5db6cfce84117f96f1bdc2b494fbf9dcaaed2343 adds native navigation from 35 tracked desktop icons and 32 sidebars plus native generation of one expected Frappe Framework app icon (hook title differs from tracked Framework), 573 sidebar items, exact names and full repeated persisted-row snapshots, four physical-column validated functional projections including role/child order; no personal navigation, link traversal, copied source rows or cache publication. Native acceptance pending. CCPC background processing review 49186919070 in_progress; CCPC native background processing review 49186919073 in_progress. Actual native49186919073/job151312666071 FULL SUCCESS at f4a1b4d: 36 desktop icons (including one natively generated app icon),32 workspace sidebars,573 sidebar items, all four functional projections, repeat snapshots, previous stages,13-table/16251-row restore (7.95s limited restore), credential revocation, original-site nine-service Docker lifecycle and immutable image reuse PASS; background49186919070 SUCCESS. Browser navigation/effective user access not tested. Next draft PR47 2efa4bdb64dbbeff6f27168467dd9cf656fa7c60/blob 787e6574afdd66716131b1360f56cb42e15c58d0 reconstructs exact pinned User impersonate Permission Type via native import (three generated Custom Fields on permission/share metadata, no new grants), nine ERPNext install Custom Fields, eight navbar items via native Frappe then ERPNext setup; tests exact field identities/effective metadata/physical columns, repeat functional stability, preserved DocPerm and absence of custom/share grants, three functional projections and complete schema equality. No stored action execution, links followed, copied source rows or cache publication. Native acceptance pending; property setters/accounting single defaults and other fixtures remain separate gates. CCPC native background processing review 49203616884 in_progress; CCPC background processing review 49203616858 in_progress. Native49203616884/job151366635836 FAILED at native navbar initialization after all ten prior bootstrap markers and native permission/custom-field identity, effective metadata, physical columns, repeat and unchanged grant checks passed; background49203616858 SUCCESS. Pinned source inspection: Frappe has four standard_help_items and no standard_navbar_items, ERPNext supplies one conditional Delete Demo Data settings hook. Fresh Frappe installation precedes ERPNext registration; partial target already registers both apps, so combined-hook preflight was incorrect. Correction 99915b2fc5403a141a3745e87bae9fc71c86b5b4/blob 566df00e259ceaf33ad384f87fb84a4ca584632a checks exact app-specific hook inventory, reproduces Frappe installer append/save with Frappe-only hooks (no registry changes or monkeypatch), then native ERPNext help initializer; requires eight exact ordered help labels and repeat functional stability, no client action execution, and retains all existing functional/schema/grant oracles. Corrected native49212170711 and background49212170599 queued at first observation. Final acceptance pending; no live changes or cache publication. Actual corrected native49212170711/job151394163015 FULL SUCCESS at 99915b2: one Permission Type,12 Custom Fields,8 Navbar Items; three functional projections, preserved grants, repeated functional stability and exact physical schema equality, all previous stages, 13-table/16251-row restore (7.99s limited restore), credential revocation, original-site nine-service Docker lifecycle and immutable image reuse PASS; background49212170599 SUCCESS. Next draft PR47 cf39ec7213000f7926bddb1e24c90075265dc062/blob be3938700194917162346a26a74bda367dad024c rehearses native set_default_print_formats and toggle_hidden_fields only, validates four pinned accounting visibility defaults, effective metadata, exact subset functional hashes against independent fresh install, repeat functional stability (not audit identity), preserved grants and scheduler/queue state, physical schema equality. Source review found broader Stock Settings may enqueue description cleanup and Accounts Settings may alter reconciliation scheduling; defer broad settings save pending dedicated review. No claim all 181 setters reconstructed; no source row transfer, cache publication or live changes. Native acceptance pending. CCPC native background processing review 49213430752 in_progress; CCPC background processing review 49213430757 in_progress. Native49213430752/job151398231589 FAILED at native selected property setter repeat after all eleven prior markers and selected initial registration/metadata checks; background49213430757 SUCCESS. Exact failing assertion not identified by previous stage label. Pinned PropertySetter.validate deletes existing definitions on insertion and native delete_doc enqueues dynamic-link cleanup after commit; replacement can also create Deleted Document rows. Correction e72eecda574f09ffd10470170f21e8c06a3347e7/blob e5698b72f4b9e34c1f6ed163877dc852a82cd464 seeds only empty target via native helpers; guarded repeat requires exact same in-memory functional receipt and performs no writes, rejects incomplete receipt, compares full persisted rows and checks deletion history/queue/grants/credentials separately. Initial registration must also preserve queue and deletion history. This is guarded same-run replay, not upstream native helper idempotence or a durable cache receipt; unchanged fresh-install functional oracle and schema equality required. Corrected native49214009902 and background49214009862 queued at first observation. Actual corrected native49214009902/job151400088715 FULL SUCCESS at e72eecda574f09ffd10470170f21e8c06a3347e7: eight print defaults and 67 accounting visibility Property Setters (75/181, 106 remaining), independent functional projections, guarded repeat full rows, unchanged grants/schema/queue/deletion history, earlier eleven stages, credential revocation and original-site nine-service Docker lifecycle PASS. This remains same-run guarded replay, not durable reuse or restored-site HTTP acceptance. Next review commit f95bb988db4d1dcbc1d4980e55c5cc0c1e5f5c29/blob 9f8aca36deb8e869612fe62bbc4470c9ec1bfc42 adds native two pinned HTML Letter Heads and generated selected defaults plus native Currency Exchange Settings and one request/one result child. Install flag skips upstream external validation; test guards requests.get against unexpected access, compares pinned letterhead content, exact independent five SQL projections, repeats native letterhead skip and verifies currency snapshot without recreating children, preserves grants, scheduler, property records, deletion history, credentials and schema. No rendering or exchange lookup, no full defaults/patch acceptance, source row transfer or cache publication. Native49214911514 and background49214911489 in progress at observation. Native49214911514/job151402991428 FAILED at independent Currency Exchange Settings raw tabSingles projection after all twelve prior bootstrap markers, CCPC_LETTER_CURRENCY_PASS, and independent Letter Head and Letter Head defaults projections passed; background49214911489 SUCCESS. Pinned Frappe Document.update_single writes all persisted fields to tabSingles and set_user_and_timestamp generates modified locally. Raw cross-install equality incorrectly includes independently generated audit timestamps (plausible cause; exact mismatch not yet demonstrated). Correction 623097d507fdfc379347df4685b0d91190d57ad1/blob f6aabf2b9fb0c3e5bb39b75e38f4b1eca9e73471 separates only creation/modified values from functional equality; checks exact audit field presence/null shape, uniqueness and parseable timestamps with non-null modified, retains exact all other fields and child projections; on mismatch reports reviewed field names only, no values/hashes. Full same-run persisted snapshots remain exact, no source audit copying. Corrected native49216203938 and background49216203941 in progress at observation. Actual corrected native49216203938/job151407130392 FULL SUCCESS at 623097d: validated currency audit field shape/presence and all five independent letterhead/currency functional projections, earlier stages, guarded repeats, credential revocation and original-fixture populated Docker lifecycle PASS; background49216203941 SUCCESS. Audit timestamp separation resolved prior comparison failure without excluding other functional fields. Next 38ebef8bb90799f8077c25e2ecb79fb3d423b217/blob a677d86eb95b367660e56628ea68ee60ef0217a3 reconstructs 23 pinned Frappe standard Web Templates and 153 child fields, verifies all tracked JSON/HTML pairs, clean source and path, standard source lookup without rendering, exact names and persisted repeat snapshots, two independent functional projections including ordered child fields, unchanged properties/grants/schema/scheduler/deletion history/credentials. No published pages, Jinja evaluation, source row copying or cache publication. Native49216800883 pending and background49216800856 in progress at observation; acceptance pending. Native49216800883/job151409010232 FAILED at native web template source inventory after all thirteen prior bootstrap markers including letter/currency; background49216800856 SUCCESS. Review of all 23 exact pinned Frappe JSON definitions confirms 15 explicit Website module declarations and eight omitted: Hero with Right Image, Section with CTA, Section with Embed, Section with Image Grid, Section with Small CTA, Slideshow, Standard Navbar, Testimonial. WebTemplate.get_template_folder uses self.module or Website; native import does not require synthesizing module values. Correction d231b5b9a28674ca641585e8eb63299e4b4a0a32/blob 1d58f9f81fbc10ddc8057da247e00ac945d3a68d requires exactly these eight omissions, all 15 explicit modules, native persisted absent values for implicit definitions, unchanged path lookup/source/23 parent/153 child inventory, independent full functional projections and repeat snapshots; finer diagnostic stages. Corrected native49217674962 and background49217674946 in progress at observation. Native49217674962/job151411788689 FAILED at native web template source module after all thirteen prior bootstrap markers; background49217674946 SUCCESS. Correction to earlier inventory: Standard Footer also omits module (exact pinned blob c0567f8b44877ba477c01ee6cffd6f58ea635ead), giving NINE implicit and FOURTEEN explicit modules, not eight/fifteen. Prior correction omitted this known source record; test implementation defect, not application defect. New commit a3404f9b83fa1903db2dc6f1a955812393647cb6/blob 026678c984e620920f00acb99d93e4e81983eb79 enumerates both complete disjoint reviewed name sets, exact source inventory and omission checks, and reviewed source identity in module/path diagnostic stages; unchanged 23/153 counts, persisted fallback checks, repeat snapshots and independent functional projections. Corrected native49219409652 and background49219409788 in progress at observation. No acceptance, rendering, publication, merge or live changes. No template acceptance, rendering, cache publication or live changes. No live changes. No full currency acceptance, cache publication, merge or live changes. No live changes. No cache publication/live changes; all 181 property setters not yet accepted.

## Disposition rule

Every observed nonempty table is assigned exactly one review category below. Categories are **not** authorization to export data. All nonallowlisted tables remain excluded until individually approved in code review and tested. New or changed populated-table inventory must be investigated before any reusable database cache contract is enabled. Empty tables remain schema-only unless a specific reviewed policy changes. Do not copy Redis, source site configuration, source credentials, session rows or live business data. No database cache publication yet.

## Exact runner-local restoration already verified

Current 13-table rehearsal only. Full cache publication is still prohibited. The two empty UOM tables are included in the allowlist but not in the populated-table count.

| Table | Observed rows |
|---|---:|
| `tabCountry` | 250 |
| `tabCurrency` | 149 |
| `tabDocField` | 13641 |
| `tabDocPerm` | 1114 |
| `tabDocType` | 810 |
| `tabDocType Action` | 5 |
| `tabDocType Link` | 100 |
| `tabDocType State` | 20 |
| `tabLanguage` | 82 |
| `tabModule Def` | 32 |
| `tabRole` | 48 |

Subtotal: 11 populated tables, 16251 rows.

## Reconstruct fresh identities and their dependent records

Do not transfer source rows. Use reviewed native initialization functions, verify exact identity/role relationships and new credentials, and explicitly review side effects. Has Role includes role-profile children as well as user assignments; reconstruct parent-specific relationships, never bulk-copy.

| Table | Observed rows |
|---|---:|
| `__Auth` | 1 |
| `tabHas Role` | 677 |
| `tabNotification Settings` | 2 |
| `tabRole Profile` | 5 |
| `tabUser` | 2 |
| `tabUser Type` | 2 |
| `tabWorkflow Action Master` | 3 |
| `tabWorkflow State` | 3 |

Subtotal: 8 populated tables, 695 rows.

## Reconstruct or exclude sensitive/mixed state

No bulk export or import. Explicit field/key review and native reconstruction are required if needed. Deleted Document may contain serialized documents; File and Letter Head require separate attachment/path handling. DefaultValue and Singles can mix application defaults, user settings, credentials or integration config. Patch Log must never be marked complete merely to make a test pass. Installed Application must be independently derived from pinned source and actual install/patch verification.

| Table | Observed rows |
|---|---:|
| `tabCurrency Exchange Settings Details` | 1 |
| `tabCurrency Exchange Settings Result` | 1 |
| `tabDefaultValue` | 84 |
| `tabDeleted Document` | 11 |
| `tabDoctype To Sync` | 6 |
| `tabFile` | 2 |
| `tabInstalled Application` | 2 |
| `tabLetter Head` | 2 |
| `tabNotification` | 4 |
| `tabNotification Recipient` | 5 |
| `tabPatch Log` | 771 |
| `tabPegged Currency Details` | 6 |
| `tabScheduled Job Type` | 82 |
| `tabSession Default` | 1 |
| `tabSingles` | 997 |

Subtotal: 15 populated tables, 1975 rows.

## Pinned standard application fixtures — separate review required

Candidate only. Prefer native regeneration from the exact pinned apps, including setup/install hooks, fixture sync and verified customizations. No table is approved for reuse merely because its fresh-install rows look standard. Review code, query text, URLs, template data, permission links, hooks and field defaults; verify exact selected rows against pinned source and expected install-generated data. Do not copy arbitrary custom records.

| Table | Observed rows |
|---|---:|
| `tabCustom Field` | 12 |
| `tabDashboard` | 9 |
| `tabDashboard Chart` | 49 |
| `tabDashboard Chart Field` | 2 |
| `tabDashboard Chart Link` | 44 |
| `tabDashboard Chart Source` | 3 |
| `tabDesktop Icon` | 36 |
| `tabDomain` | 2 |
| `tabForm Tour` | 2 |
| `tabForm Tour Step` | 2 |
| `tabIncoterm` | 11 |
| `tabModule Onboarding` | 9 |
| `tabNavbar Item` | 8 |
| `tabNotification Type` | 5 |
| `tabNumber Card` | 50 |
| `tabNumber Card Link` | 30 |
| `tabOnboarding Permission` | 23 |
| `tabOnboarding Step` | 48 |
| `tabOnboarding Step Map` | 54 |
| `tabOperation` | 1 |
| `tabPage` | 15 |
| `tabPermission Type` | 1 |
| `tabPortal Menu Item` | 13 |
| `tabPrint Format` | 43 |
| `tabPrint Style` | 4 |
| `tabProperty Setter` | 181 |
| `tabReport` | 193 |
| `tabReport Filter` | 1 |
| `tabRepost Allowed Types` | 5 |
| `tabSuccess Action` | 6 |
| `tabWeb Form` | 6 |
| `tabWeb Form Field` | 40 |
| `tabWeb Template` | 23 |
| `tabWeb Template Field` | 153 |
| `tabWebsite Theme` | 1 |
| `tabWorkspace` | 19 |
| `tabWorkspace Chart` | 13 |
| `tabWorkspace Link` | 473 |
| `tabWorkspace Number Card` | 31 |
| `tabWorkspace Shortcut` | 15 |
| `tabWorkspace Sidebar` | 32 |
| `tabWorkspace Sidebar Item` | 573 |

Subtotal: 42 populated tables, 2241 rows.

## Remaining acceptance gates

1. Verify actual native account bootstrap with separate target DB user, Redis and site root; prove correct new password and rejected original/wrong password. Require source schema/count preservation and source data integrity for relevant metadata. Verify cleanup and absence of sessions or unexpected queue/email side effects.
2. Establish supported initialization of standard app fixtures, mixed defaults, installed-app registry and patch state. Compare against a separately installed synthetic oracle; verify exact standard role/permission semantics and no credential data carried into the candidate. Do not mark pending patches complete to force a pass. Verify native scheduler and workers can operate on the independently reconstructed site.
3. Verify actual HTTP authentication/logout and native private-file/permission boundaries on the restored target, with distinct sessions and fresh credentials. Run full import, duplicate prevention, scheduler and worker drain, Redis evidence and restoration lifecycle on that target, not just on the original fresh site.
4. Only after complete restored-site acceptance, design a versioned exact-key cache manifest with reviewed source identity, architecture, MariaDB/image inputs, policy version, schema and content hashes, size/type/path checks and fresh-run credential generation. Restrict publication to verified hosted branches and successful tests. No credentials, source config or Redis payloads in cache. A checksum is not a signature; repository/cache writers remain trust boundary. Prove fresh-run cache hit and full acceptance; measure end-to-end savings against fresh installation, including restore verification. If the safe reconstruction is slower or less reliable, retain native fresh install instead.
5. Production compatibility, independent writer exclusion, backup and recovery and recurring maintenance require separate acceptance. No merge or live operations authorized by this review.

