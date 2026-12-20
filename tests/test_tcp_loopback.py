import asyncio
import unittest

from tests.ha_stubs import load_modules

modules = load_modules()
protocol = modules.protocol
const = modules.const


class TCPTests(unittest.IsolatedAsyncioTestCase):

    async def test_control_frames(self):
        received = asyncio.get_running_loop().create_future()

        async def receiver(reader, writer):
            data = await reader.read()
            received.set_result(data)
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(
            receiver, "127.0.0.1", 0
        )

        async with server:
            port = server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", port
            )

            payloads = [
                b"\x0a",
                b"\x0b\x01",
                b"\x0b\x02",
                b"\x0b\x03",
            ]

            for payload in payloads:
                packet = protocol.Frame(
                    2, 3, 1, bytes(8),
                    const.CMD_CONTROL, payload
                ).encode()

                writer.write(packet)

            await writer.drain()
            writer.close()
            await writer.wait_closed()

            data = await asyncio.wait_for(received, 5)
            frames, junk = protocol.FrameParser().feed(data)

            self.assertEqual(junk, b"")
            self.assertEqual(len(frames), 4)

            for frame, payload in zip(frames, payloads):
                self.assertEqual(frame.data, payload)
                self.assertEqual(frame.cmd, const.CMD_CONTROL)
                self.assertTrue(frame.crc_ok)


if __name__ == "__main__":
    unittest.main()
