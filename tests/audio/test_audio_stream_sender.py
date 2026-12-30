"""The audio for a client on /ws/audio comes from the thread that plays it,
the websocket belongs to the server's loop. Sent from the playing thread, a
full socket buffer raised "attached to a different loop", and the client heard
nothing more until it reconnected."""

import asyncio
import threading

from services.audio_stream import AudioStreamSender
from services.pub_sub import PubSub


class Socket:
    """Its buffer is always full: every write waits for a future of the loop
    it was made on, the way a websocket drains."""

    def __init__(self, broken=False):
        self.loop = asyncio.get_running_loop()
        self.received = []
        self.broken = broken
        self.attempts = 0

    async def send_bytes(self, data):
        self.attempts += 1
        if self.broken:
            raise RuntimeError("the client is gone")
        drained = self.loop.create_future()
        self.loop.call_soon_threadsafe(drained.set_result, None)
        await drained
        self.received.append(data)


def play_on_another_thread(events, chunks):
    async def play():
        for chunk in chunks:
            await events.publish("audio", chunk)

    thread = threading.Thread(target=lambda: asyncio.run(play()))
    thread.start()
    return thread


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


def test_audio_played_on_another_thread_arrives_complete_and_in_order():
    chunks = [bytes([n]) for n in range(50)]

    async def run():
        socket, events = Socket(), PubSub()
        sender = AudioStreamSender(socket.send_bytes)
        events.subscribe("audio", sender.push)
        thread = play_on_another_thread(events, chunks)
        await until(lambda: len(socket.received) == len(chunks))
        thread.join()
        sender.close()
        return socket.received

    assert asyncio.run(run()) == chunks


def test_a_client_that_is_gone_does_not_stop_the_playback():
    async def run():
        socket, events = Socket(broken=True), PubSub()
        sender = AudioStreamSender(socket.send_bytes)
        events.subscribe("audio", sender.push)
        play_on_another_thread(events, [b"a", b"b", b"c"]).join()
        await until(lambda: socket.attempts)
        await asyncio.sleep(0.05)
        return socket.attempts

    assert asyncio.run(run()) == 1
