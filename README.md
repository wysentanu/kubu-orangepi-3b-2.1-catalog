# kubu-orangepi-3b-2.1-catalog

Personal ARM64 / RK3566 application catalog for **Orange Pi 3B v2.1** running [Kubu](https://github.com/wysentanu/kubu) — featuring hardware-accelerated and custom stacks (such as Immich with RKNN NPU / Mali OpenCL passthrough) with real offline app logos.

## Included Apps

- **Brave** (`brave`)
- **Fleet** (`fleet`)
- **Freqtrade** (`freqtrade`)
- **Immich** (`immich` — RK3566 RKNN NPU + `/dev/rga`, `/dev/dri`, `/dev/mpp_service`, `/dev/dma_heap`)
- **Linkding** (`linkding`)
- **Navicord** (`navicord`)
- **Plane** (`plane`)
- **Tailscale** (`tailscale`)

## Add to Kubu (Higher Priority Overlay)

```bash
kubu catalog add orangepi-3b --url https://github.com/wysentanu/kubu-orangepi-3b-2.1-catalog.git --priority 10
kubu catalog sync
```

## Validate Locally

```bash
./scripts/validate.sh
./scripts/validate.sh --docker
```

## License

Apache-2.0 — see [LICENSE](LICENSE).
