# Python console host

- Edit shared screens, translations, styles and icons in
  [DoctorRemoteControl/dsp408-console-ui](https://github.com/DoctorRemoteControl/dsp408-console-ui).
  Import a pinned revision with its exporter as described in the README.
- The wheel serves the files listed in `dsp408_controller/web/console-ui.json`
  offline. Keep those files byte-identical to the pinned source.
- Maintain `dsp408_controller/web/console-adapter.js`, the loopback service,
  device connections and Python protocol code in this repository.
- Run `python3 -m unittest discover` to verify device behavior and the bundled
  assets. Run the installed browser smoke test when changing the host or wheel.
