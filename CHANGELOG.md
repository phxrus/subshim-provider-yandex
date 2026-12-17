# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.md).

## [Unreleased]

### Fixed
- Yandex provider advertises `ProviderFeature.GET_ALBUM` while `get_album` always returns `None` because `YandexAPI` has no album endpoint; `GET_ALBUM` capability removed so declared capabilities match implemented methods.

## [0.2.0] - 2026-12-29

### Fixed
- Yandex provider advertises `ProviderFeature.GET_ALBUM` while `get_album` always returns `None` because `YandexAPI` has no album endpoint; `GET_ALBUM` capability removed so declared capabilities match implemented methods.
