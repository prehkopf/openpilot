"""Run inside the isolated guest CPython process created by arm_cpu_bench."""

import json
import multiprocessing
import platform
import sys
import unittest
from pathlib import Path


RESULT_PREFIX = "RP75_ARM_PYTHON_RESULT "


def receive_frame(connection) -> None:
  from msgq.visionipc import VisionIpcClient

  client = VisionIpcClient("rp75-arm-bridge", 0, False)
  assert client.connect(True)
  connection.send(client.buffer_len)
  frame = client.recv(timeout_ms=5000)
  assert frame is not None
  connection.send((frame.width, frame.height, frame.frame_id, client.timestamp_sof, client.timestamp_eof, bytes(frame.data[:16])))
  connection.close()


def check_frame_transfer() -> None:
  from msgq.visionipc import VisionIpcServer

  context = multiprocessing.get_context("fork")
  receive, send = context.Pipe(duplex=False)
  consumer = context.Process(target=receive_frame, args=(send,))
  consumer.start()
  send.close()
  try:
    server = VisionIpcServer("rp75-arm-bridge")
    server.create_buffers(0, 3, 64, 32)
    server.start_listener()
    assert receive.poll(5), "VisionIPC consumer connection timed out"
    payload = bytearray(receive.recv())
    pattern = bytes(range(16))
    payload[:16] = pattern
    server.send(0, payload, frame_id=1337, timestamp_sof=101, timestamp_eof=202)
    assert receive.poll(5), "VisionIPC cross-process frame timed out"
    assert receive.recv() == (64, 32, 1337, 101, 202, pattern)
    consumer.join(5)
    assert consumer.exitcode == 0
  finally:
    if consumer.is_alive():
      consumer.kill()
      consumer.join()
    receive.close()


def main() -> None:
  package_root = Path(sys.argv[1]).resolve()
  sys.path.insert(0, str(package_root))
  import msgq.ipc_pyx as ipc
  import msgq.visionipc.visionipc_pyx as visionipc

  assert platform.machine() == "aarch64" and sys.version_info[:2] == (3, 12)
  assert all(Path(module.__file__).resolve().is_relative_to(package_root) for module in (ipc, visionipc))
  suite = unittest.defaultTestLoader.discover(str(package_root / "msgq"), top_level_dir=str(package_root))
  result = unittest.TextTestRunner().run(suite)
  if not result.wasSuccessful() or result.testsRun != 29 or result.skipped:
    raise SystemExit(1)
  check_frame_transfer()
  summary = {"python": platform.python_version(), "machine": platform.machine(), "tests_passed": result.testsRun,
             "visionipc_cross_process_frame_verified": True}
  print(RESULT_PREFIX + json.dumps(summary), flush=True)


if __name__ == "__main__":
  main()
