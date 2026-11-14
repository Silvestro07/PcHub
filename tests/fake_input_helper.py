"""Stands in for the Windows hook helper in tests: speaks the same protocol, but the events are scripted."""
import os
import sys
import time
from multiprocessing.connection import Client

port, outPath = int(sys.argv[1]), sys.argv[2]
connection = Client(("127.0.0.1", port), authkey=bytes.fromhex(os.environ["PCHUB_HELPER_KEY"]))
answers = []
while True:
    message = connection.recv()
    if message[0] == "cfg":
        connection.send(("t", time.monotonic()))
        connection.send(("k", 1, 0x41, 30, True, False, time.monotonic()))
        connection.send(("k", 2, 0x42, 48, True, False, time.monotonic()))
        connection.send(("m", 3, 0x020B, 5, 6, 0, False, "x1", time.monotonic()))
        connection.send(("ready",))
    elif message[0] == "r":
        answers.append((message[1], message[2]))
        with open(outPath, "w") as handle:
            handle.write(repr(answers))
    elif message[0] == "quit":
        break
