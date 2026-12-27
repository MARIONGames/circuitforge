"""Run one ngspice control script through the ngspice shared library.

Runs as its own process so that a crash or a hang in the library cannot take the caller down.
Usage: python ngspice_worker.py <library> <deck file>
"""
import ctypes
import os
import sys


def main(library, deck):
    if os.name == "nt":
        os.add_dll_directory(os.path.dirname(os.path.abspath(library)))
    engine = ctypes.CDLL(os.path.abspath(library))
    text_callback = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
    exit_callback = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_bool, ctypes.c_bool,
                                     ctypes.c_int, ctypes.c_void_p)

    @text_callback
    def on_text(message, _ident, _user):
        line = message.decode("utf-8", "replace")
        stream, _, rest = line.partition(" ")
        if stream == "stderr":
            sys.stderr.write(rest + "\n")
        else:
            sys.stdout.write((rest if stream == "stdout" else line) + "\n")
        return 0

    @text_callback
    def on_status(_message, _ident, _user):
        return 0

    @exit_callback
    def on_exit(status, _immediate, _quit, _ident, _user):
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(status)
        return 0

    engine.ngSpice_Init(on_text, on_status, on_exit, None, None, None, None)
    code = engine.ngSpice_Command(("source " + os.path.basename(deck)).encode())
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1 if code else 0)


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(sys.argv[2])))
    main(sys.argv[1], sys.argv[2])
