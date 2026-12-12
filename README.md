# subshim-provider-yandex

Yandex Music provider for [subshim](https://github.com/phxrus/subshim).

A thin Subsonic-compatible gateway that lets Subsonic clients (Symfonium,
DSub, Feishin, substreamer, …) play music from Yandex Music. This package is
a separate, installable distribution that registers a `MusicProvider`
subclass in the `subshim.providers` entry-point group.

## Install

Install alongside subshim:

```bash
pip install subshim-provider-yandex
```

## Status

early alpha (0.x). Package scaffold only — no Yandex API logic yet (that
lands in item 112 of the subshim project). The provider class raises
`NotImplementedError` in every method until the upstream client is wired.

## License

[MIT](LICENSE)
