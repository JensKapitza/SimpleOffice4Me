#!/usr/bin/env bash
# Never use a forced or lazy detach: publishing must wait for a clean unmount.
unmount_image_mount() {
  local target="$1" delay
  for delay in 0 0.25 0.5 1 2 4; do
    if [[ "$delay" != 0 ]]; then sleep "$delay"; fi
    if sudo umount -- "$target"; then
      return 0
    fi
    printf 'Waiting for the disposable image mount to be released: %s\n' "$target" >&2
  done
  printf 'Image mount could not be cleanly unmounted: %s\n' "$target" >&2
  return 1
}
