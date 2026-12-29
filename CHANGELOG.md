# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.0.5] - 2026-12-28

### Added
- Add SIGPIPE 141 exit and piped stderr telemetry helpers ([e3fb83d](https://github.com/tomdstanton/clio/commit/e3fb83dac824404227e13b82113e79a56e5770a6))

### Changed
- Replace Cli.run with Cli.__call__ and purge pre-v0.0.5 API and plan redundancies ([63f9970](https://github.com/tomdstanton/clio/commit/63f9970a3f8bd8c0e7b7da223cd81ddab3779acc))
- Replace domain-specific step helpers with general stream color and spinner primitives ([6219814](https://github.com/tomdstanton/clio/commit/6219814da2968bd3abc6dc284318bf47e6fc147e))

### Documentation
- Restored logo ([d5d5811](https://github.com/tomdstanton/clio/commit/d5d58113096f377377722eda1223690c0a381cfa))
- Add termynal ([b095f1e](https://github.com/tomdstanton/clio/commit/b095f1e69f052d050ba3f60afd24f56733d3db4b))
- More Roman-esque! ([6fdf7ec](https://github.com/tomdstanton/clio/commit/6fdf7eca91ecf4e5201552bb55bff1f7b44dc85f))
- Added logo ([833cbc7](https://github.com/tomdstanton/clio/commit/833cbc7102eb989957ce2ecfd14adaebac56944e))
## [0.0.4] - 2026-12-19

### Added
- Improve markdown parser ([437a436](https://github.com/tomdstanton/clio/commit/437a4365d7eb341e575cf3d276291c7a29fea8bb))
- Added regression testing and roadmap ([a642a08](https://github.com/tomdstanton/clio/commit/a642a08b0caefe788b667715992f6b76331c56ad))

### Fixed
- Pythonpath for CI ([dd9ecd2](https://github.com/tomdstanton/clio/commit/dd9ecd2d34b527dca4d5c2c521c605041c42b63e))
- Updated tests/test_cli_core.py:234-335 to set COLUMNS=100 ([1751229](https://github.com/tomdstanton/clio/commit/17512294ac99f55b5f6d3abeaca72905dbdf953d))

### Documentation
- Added xy benchmark plots ([017a9a3](https://github.com/tomdstanton/clio/commit/017a9a3e4254c859da741cc842c00421393bf8c4))
- Updated benchmarks ([f1ad077](https://github.com/tomdstanton/clio/commit/f1ad0774c9f7b747864054f6187821310d85ed5a))
## [0.0.3] - 2026-12-16

### Added
- Remove mcp func ([4ef7b0c](https://github.com/tomdstanton/clio/commit/4ef7b0c02f774ca28a896137e3b7d921195b3fbb))
## [0.0.2] - 2026-11-12

### Added
- Added boxes! ([1233f76](https://github.com/tomdstanton/clio/commit/1233f76baef30034e46aaba5346028c24772c446))
- Added async, spinners and removed argparse! ([1b6cd2b](https://github.com/tomdstanton/clio/commit/1b6cd2bedaca761bfb9d934b202ded3ef2fd4bb5))

### Fixed
- Package name ([2849ab9](https://github.com/tomdstanton/clio/commit/2849ab96541e70f4365bc8321f1ee4c5b4738e20))
- Src/clio/runner.py ([fbc62c7](https://github.com/tomdstanton/clio/commit/fbc62c735df9df60d8abfc235bd91e6d49fb504d))
## [0.0.1] - 2026-10-21

### Added
- Add benchmarks ([f9422e1](https://github.com/tomdstanton/clio/commit/f9422e14be578724f6872c8b1e5b460a98aad6d1))

### Fixed
- Publish workflow ([7100dbf](https://github.com/tomdstanton/clio/commit/7100dbf36ad290ec03ee8e0caa1fb35828c75705))
- Publish workflow ([0059910](https://github.com/tomdstanton/clio/commit/005991008e87b585eb8e36712695a261c5b1bdfe))
