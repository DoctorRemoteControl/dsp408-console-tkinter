"""Channel Links confirmation and restart smoke test against loopback."""

import tkinter as tk
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dsp408_controller.link_groups import LinkEditStore
from dsp408_controller.links import UsbDevice
from dsp408_controller.protocol import MINI_FIRMWARE, encode_frame
from dsp408_controller.ui import ControllerWindow
from tests.gui_smoke import wait
from tests.test_link_group_edits import LinkEditingDsp, edit_requests, editing_peer, emulated_hid
from tests.test_session import reply


def open_editor(root, peer, directory):
    app = ControllerWindow(root)
    app.channel_links.store = LinkEditStore(Path(directory))
    app.host.set(peer.server_address[0])
    app.port.set(str(peer.server_address[1]))
    app.connect_button.invoke()
    wait(root, app.channel_links.ready)
    app.channel_links_button.invoke()
    wait(root, lambda: app.status_code[0] == 'link_group_loaded')
    return app, app.channel_links


def check_lan_restart():
    with TemporaryDirectory() as directory, editing_peer('DSP408 V0104') as peer:
        root = tk.Tk()
        app, editor = open_editor(root, peer, directory)
        start = len(peer.dsp.requests)
        assert editor.table.item('0', 'values') == ('InA', 'Independent')
        editor.table.selection_set('3', '0')
        root.update()
        editor.create.invoke()
        wait(root, lambda: editor.preview is not None)
        assert 'InA leads' in editor.impact.cget('text')
        assert 'to InD' in editor.impact.cget('text')
        assert edit_requests(peer.dsp, start) == []
        peer.reply_overrides[(0x3B, (0, 9))] = encode_frame(reply(1, b'bad-ack'))
        editor.apply_button.invoke()
        wait(root, lambda: app.worker is None)
        assert app.status_code[0] == 'link_edit_interrupted'
        assert edit_requests(peer.dsp, start) == [(0x3B, (0, 9))]
        app.close()

        root = tk.Tk()
        app, editor = open_editor(root, peer, directory)
        try:
            assert editor.saved and editor.resume_button.winfo_manager()
            assert editor.table.item('3', 'values') == ('InD', 'Unknown')
            assert edit_requests(peer.dsp, start) == [(0x3B, (0, 9))]
            editor.resume_button.invoke()
            wait(root, lambda: app.status_code[0] == 'link_edit_applied')
            assert editor.table.item('3', 'values') == ('InD', 'Owner InA · Members InA, InD')
            wait(root, editor.ready)
            editor.table.selection_set('3')
            root.update()
            editor.dissolve.invoke()
            wait(root, lambda: editor.preview is not None)
            assert 'keep their current processing settings' in editor.impact.cget('text')
            editor.apply_button.invoke()
            wait(root, lambda: app.status_code[0] == 'link_edit_applied')
            assert editor.table.item('3', 'values') == ('InD', 'Independent')
            assert not editor.saved and editor.store.load(peer.server_address) is None
            assert edit_requests(peer.dsp, start) == [
                (0x3B, (0, 9)), (0x3B, (3, 0)), (0x12, ()),
                (0x3B, (0, 1)), (0x3B, (3, 8)), (0x12, ()),
            ]
            print('Tkinter channel link preview, confirmation, restart/resume, and dissolution passed.')
        finally:
            app.close()
            wait(root, lambda: app.worker is None)


def check_mini_usb_selector():
    devices = [UsbDevice('/dev/hidraw8', 'Other DSP', True), UsbDevice('/dev/hidraw9', 'Mini attached', True)]
    for firmware in MINI_FIRMWARE:
        dsp = LinkEditingDsp(firmware)
        with TemporaryDirectory() as directory, emulated_hid(dsp) as usb, \
             patch('dsp408_controller.ui.list_usb_devices', return_value=devices), \
             patch('dsp408_controller.ui.HidLink.open', return_value=nullcontext(usb)) as open_usb:
            root = tk.Tk()
            app = ControllerWindow(root)
            app.channel_links.store = LinkEditStore(Path(directory))
            try:
                app.mode.set('USB')
                app.change_mode()
                app.usb_box.current(1)
                app.usb_box.event_generate('<<ComboboxSelected>>')
                root.update()
                app.connect_button.invoke()
                editor = app.channel_links
                wait(root, editor.ready)
                open_usb.assert_called_once_with('/dev/hidraw9')
                assert app.firmware.get() == firmware
                assert not app.simulation_button.winfo_manager()
                app.channel_links_button.invoke()
                wait(root, lambda: app.status_code[0] == 'link_group_loaded')
                assert editor.table.get_children() == tuple(map(str, range(8)))
                editor.table.selection_set('4', '7')
                root.update()
                editor.create.invoke()
                wait(root, lambda: editor.preview is not None)
                assert 'crossover, PEQ and compressor' in editor.impact.cget('text')
                assert not edit_requests(dsp)
                editor.apply_button.invoke()
                wait(root, lambda: app.status_code[0] == 'link_edit_applied')
                assert editor.table.item('7', 'values') == ('Out4', 'Owner Out1 · Members Out1, Out4')
                assert edit_requests(dsp) == [(0x3B, (4, 9)), (0x3B, (7, 0)), (0x12, ())]
            finally:
                app.close()
                wait(root, lambda: app.worker is None)
    print('Tkinter Mini and Mini Pro discovery, USB selection and checked link creation passed.')


def main():
    check_lan_restart()
    check_mini_usb_selector()


if __name__ == '__main__':
    main()
