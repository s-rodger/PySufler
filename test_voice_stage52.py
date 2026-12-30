"""Contract tests with fake SSH processes, synthetic PCM and no external network."""
import asyncio
from dataclasses import asdict, replace
import io
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock
import wave

import numpy as np
from pysufler import oral, xtts_tunnel
from pysufler.audio import _subtract_spill
from pysufler.echo import PlaybackEcho
from pysufler.speech import SpeechProfile, SpeechProfiles, SpeechService, http_audio, _voice_upload
from pysufler.streaming import CancellationToken
from pysufler.voice_samples import SampleRecorder
from pysufler.xtts_tunnel import HomeTunnel, OWNER_URL, DEMO_URL
from test_speech_stage5 import sample_wav


def wait_for(predicate):
    for _ in range(160):
        if predicate():
            return
        time.sleep(.015)
    raise AssertionError("timed out")


def voice(**kw):
    return replace(SpeechProfile("c"*32, engine="xtts", url=OWNER_URL, pcm_stream=True), **kw)


def mock_process():
    p = Mock(pid=712)
    p.poll.return_value=None
    return p


class TunnelTests(unittest.TestCase):
    def setUp(self):
        self.tunnel=HomeTunnel()
        self.tunnel.configure("speech-fixture", 18019)
        self.process=mock_process()
        self.addCleanup(self.tunnel.disconnect)

    def test_explicit_connect_probe_and_close_only_our_pid(self):
        with patch.object(xtts_tunnel,"socket_owner",side_effect=lambda *a:self.process.pid if self.tunnel._proc else None), \
             patch.object(xtts_tunnel,"start_ssh",return_value=self.process) as start, \
             patch.object(xtts_tunnel,"health",return_value={"state":"online","pcm":True}):
            self.tunnel.check(connect=True)
            wait_for(lambda:not self.tunnel.snapshot()['checking'])
            self.assertIs(self.tunnel.require(True),self.process)
            self.tunnel.check(connect=True)
            wait_for(lambda:not self.tunnel.snapshot()['checking'])
            start.assert_called_once_with(alias="speech-fixture", port=18019)
            self.tunnel.disconnect()
            self.tunnel.disconnect()
            self.process.terminate.assert_called_once()

    def test_connection_settings_persist_and_reject_options(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tts_ssh.json"
            tunnel = HomeTunnel(path)
            self.assertEqual(tunnel.snapshot()["alias"], "")
            tunnel.configure("speech-fixture", 18019)
            with self.assertRaises(ValueError):
                tunnel.configure("-oProxyCommand", 18019)
            with self.assertRaises(ValueError):
                tunnel.configure("speech-fixture", True)
            restored = HomeTunnel(path).snapshot()
            self.assertEqual((restored["alias"], restored["port"]), ("speech-fixture", 18019))

    def test_foreign_listener_is_not_accepted_or_killed(self):
        with patch.object(xtts_tunnel,'socket_owner',return_value=90),patch.object(xtts_tunnel,'start_ssh') as start:
            self.tunnel.check(connect=True)
            wait_for(lambda:not self.tunnel.snapshot()['checking'])
            self.assertIn("занят",self.tunnel.snapshot()["message"])
            with self.assertRaises(ValueError):
                self.tunnel.require()
            start.assert_not_called()
            self.assertFalse(self.tunnel.snapshot()['managed'])

    def test_disconnect_during_connection_cannot_resurrect(self):
        opened,release = threading.Event(),threading.Event()
        def launch(**settings):
            opened.set()
            release.wait(2)
            return self.process
        with patch.object(xtts_tunnel,'socket_owner',return_value=None),patch.object(xtts_tunnel,'start_ssh',launch):
            self.tunnel.check(connect=True)
            self.assertTrue(opened.wait(1))
            self.tunnel.disconnect()
            release.set()
            wait_for(lambda:self.process.terminate.called)
            self.assertEqual(self.tunnel.snapshot()['state'],'offline')

    def test_real_socket_not_just_listener_must_belong_to_child(self):
        self.tunnel._proc=self.process
        self.tunnel._info={"state":"online","pcm":True}
        stream=Mock()
        stream.get_extra_info.return_value=('127.0.0.1',48200)
        with patch.object(xtts_tunnel,'socket_owner',side_effect=lambda port=None:712 if port is None else 134):
            guard=self.tunnel.guard(True)
            with self.assertRaisesRegex(ValueError,'не принадлежит'):
                asyncio.run(guard('connection.connect_tcp.complete',dict(return_value=stream)))
            with self.assertRaises(ValueError):
                asyncio.run(guard('http11.send_request_headers.started',{}))

    def test_dead_ssh_loses_status_and_permission(self):
        self.tunnel._proc=self.process
        self.tunnel._info={"state":"online","pcm":True}
        self.process.poll.return_value=255
        self.assertFalse(self.tunnel.snapshot()["managed"])
        with self.assertRaises(ValueError):
            self.tunnel.guard()

    def test_health_requires_exact_audio_format(self):
        with patch.object(xtts_tunnel.httpx,'Client') as client:
            response=client.return_value.__enter__.return_value.get.return_value
            response.json.return_value={"model":"xtts-v2","language":"ru","loaded":True,"sample_rate":16000,
                                        "status":"ready","formats":["pcm","wav"]}
            with self.assertRaises(ValueError):
                xtts_tunnel.health()
            response.json.return_value.update(sample_rate=24000,data=[{"id":"demo-ruslan"},{"id":"invalid id"}])
            info=xtts_tunnel.health()
            self.assertEqual(info['voices'],['demo-ruslan'])
            self.assertTrue(info["pcm"])

    @unittest.skipUnless(os.name=="nt","Windows OpenSSH")
    def test_no_password_in_ssh_command(self):
        with patch.object(xtts_tunnel.subprocess,'Popen') as start,patch.object(Path,'is_file',return_value=True):
            xtts_tunnel.start_ssh("speech-fixture", 18019)
        args=start.call_args.args[0]
        self.assertEqual(args[-1],"speech-fixture")
        self.assertIn("StrictHostKeyChecking=yes",args)
        self.assertIn("ForwardAgent=no",args)
        self.assertIn("127.0.0.1:8019:127.0.0.1:18019",args)
        self.assertNotIn("shell",start.call_args.kwargs)


class SampleAndAudioTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=SpeechProfiles(self.root/"profiles.json")

    def test_valid_parameters_persist_and_reload(self):
        p=voice(temperature=.8,top_p=.73,top_k=20,seed=723,stream_chunk_size=20,pause_ms=350,
                pronounce=True,dictionary="UI = ю ай")
        self.store.save(asdict(p))
        again=SpeechProfiles(self.store.path)
        self.assertEqual(again.profiles[p.id],p)
        self.assertEqual(p.synthesis_params(),dict(temperature=.8,top_p=.73,top_k=20,repetition_penalty=5,
                                                     stream_chunk_size=20,seed=723))
        self.assertNotIn("seed",voice().synthesis_params())
        self.assertNotIn("stream_chunk_size",voice(pcm_stream=False).synthesis_params())

    def test_invalid_parameters_and_irrelevant_fields(self):
        for k,value in dict(temperature=float('nan'),top_p=0,top_k=200,repetition_penalty=14,
                            seed=-1,pause_ms=1800,stream_chunk_size=1,pcm_rate=48000,dictionary="bad").items():
            with self.subTest(field=k),self.assertRaises(ValueError):
                self.store.save({**asdict(voice()),k:value})

    def test_profile_samples_replaced_only_after_validation(self):
        self.store.save(asdict(voice()))
        self.store.add_samples([sample_wav(),sample_wav()],consent=True)
        a,b=self.store.profiles[self.store.active].samples
        with self.assertRaises(ValueError):
            self.store.add_samples([b'bad'],consent=True,replace=a)
        self.assertTrue(self.store.sample_path(a).exists())
        self.store.add_samples([sample_wav()],consent=True,replace=a)
        self.assertFalse(self.store.sample_path(a).exists())
        saved=SpeechProfiles(self.store.path)
        self.assertNotEqual(saved.sample_info()[0]["id"],a)
        self.assertEqual(saved.sample_info()[1]["id"],b)
        self.assertGreaterEqual(saved.sample_info()[0]["seconds"],3)

    def test_guided_duration_and_buffer_erasure(self):
        for length in (4,8,11):
            recorder=SampleRecorder()
            recorder.stream=Mock()
            pattern=np.frombuffer(sample_wav()[44:],dtype='<i2')
            data=np.resize(pattern,(16000*length,1))
            recorder._receive(data,len(data),None,None)
            self.assertGreater(recorder.peak(),0)
            if length<6:
                with self.assertRaisesRegex(ValueError,'6 до 10'):
                    recorder.finish(guided=True)
            else:
                with wave.open(io.BytesIO(recorder.finish(guided=True)),'rb') as wav:
                    self.assertEqual(wav.getnframes(),min(10,length)*16000)
            self.assertFalse(recorder.active)
            self.assertEqual(recorder.peak(),0)
            self.assertFalse(recorder._buffer[:len(data)].any())

    def test_no_sample_read_or_upload_without_managed_tunnel(self):
        path=Mock()
        with patch("pysufler.speech.httpx.AsyncClient") as http:
            for url in (OWNER_URL,"http://127.0.0.1:9001/tts","http://127.0.0.1:8019/other"):
                with self.subTest(url=url),self.assertRaises(ValueError):
                    list(http_audio(voice(url=url),"пример",[path],CancellationToken()))
            http.assert_not_called()
            path.open.assert_not_called()

    def test_repack_excludes_metadata(self):
        f=self.root/"private.wav"
        f.write_bytes(sample_wav()+b"metadata")
        self.assertNotIn(b"metadata",_voice_upload(f))

    def test_home_pcm_and_demo_parameters_only(self):
        path=self.root/"private.wav"
        path.write_bytes(sample_wav())
        requests=[]
        class Response:
            status_code=200
            headers={"content-type":"audio/pcm"}
            async def aiter_bytes(self,n):yield b'\0\0'*150
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
        class Client(Response):
            def __init__(self,**kwargs):pass
            def stream(self,method,url,**kwargs):
                requests.append(kwargs)
                return Response()
        with patch('pysufler.speech.httpx.AsyncClient',Client):
            for profile in (voice(seed=9),voice(engine='http',url=DEMO_URL),voice(engine='http',url='https://example.invalid/v1/audio/speech')):
                self.assertEqual(len(b''.join(http_audio(profile,'пример',[path],CancellationToken(),tunnel=Mock()))),300)
        self.assertEqual(requests[0]['data']['response_format'],'pcm')
        self.assertEqual(requests[0]['data']['seed'],'9')
        self.assertEqual(requests[0]['files'][0][1][0],'voice.wav')
        self.assertNotIn('files',requests[1])
        self.assertIn("temperature",requests[1]['json'])
        self.assertNotIn("temperature",requests[2]['json'])
        self.assertNotIn("files",requests[2])

    def test_pcm_playback_and_pause(self):
        out=[]
        def remote(profile,text,files,token):
            out.append(text)
            return iter([b'\x01',b'\x00'*479])
        service=SpeechService(Mock(),PlaybackEcho(),remote=remote)
        data=list(service._phrases(voice(pause_ms=300),'Привет. Готово!',(),CancellationToken()))
        self.assertEqual([len(x) for x in data],[240,7200,240])
        self.assertEqual(out,['Привет.','Готово!'])

    def test_pronunciation_and_markdown_are_local(self):
        raw="**API** через SSH. Python и UI.\nИсточники: [1] [ссылка](https://example.invalid)"
        cleaned=oral.prepare(raw,expand=True,custom='UI = ю ай')
        self.assertEqual(cleaned,"эй пи ай через эс эс эйч. Пайтон и ю ай.")
        self.assertIn('API',raw)
        self.assertNotIn("ссылка",cleaned)
        self.assertEqual(oral.prepare("Начало в зале Лотос [1] [2]."), "Начало в зале Лотос.")
        self.assertEqual(oral.sentences("Было 3.5. Дальше?"),["Было 3.5.","Дальше?"])
        self.assertEqual(oral.prepare("15:30, 01:00, 22:11, 12:31:48", expand=True),
                         "15 часов 30 минут, 1 час, 22 часа 11 минут, 12:31:48")
        self.assertEqual(oral.prepare("1%, 22 %, 15%, 2,5%", expand=True),
                         "1 процент, 22 процента, 15 процентов, 2,5 процента")

    def test_streamed_24khz_echo_reference_does_not_drift(self):
        rng = np.random.default_rng(42)
        samples = rng.integers(-5000,5000,(114104,1),dtype=np.int16)
        now = [1.]
        echo = PlaybackEcho(lambda:now[0])
        service = SpeechService(Mock(),echo)
        chunks = (samples[i:i+2048] for i in range(0,len(samples),2048))
        for block in service._tracked(chunks,"Добрый день! Это проверка синтеза русской речи.",CancellationToken(),24000):
            now[0] += len(block)/24000
        ref,_ = echo.audio_references((1,now[0]))[0]
        from scipy.signal import resample_poly
        ideal=resample_poly(samples.astype(np.float32),2,3,axis=0)
        self.assertEqual(len(ref),len(ideal))
        self.assertGreater(float(np.corrcoef(ideal[:,0],ref[:,0])[0,1]),.999)
        self.assertEqual(echo.exclude("Добрый день. Это проверка синтеза русской речи!",(1,5)), "")
        self.assertEqual(echo.exclude("Добрый день!",(1,5)), "Добрый день!")

    def test_slow_stream_keeps_real_playback_timing(self):
        now = [5.0]
        echo = PlaybackEcho(lambda: now[0])
        handle = echo.begin("Синтез с паузой.")
        audio = np.ones((1600, 1), dtype=np.float32)
        echo.record(handle, audio)
        now[0] += 1
        echo.record(handle, audio)
        now[0] += .1
        echo.end(handle)
        ref, timing = echo.audio_references((5, 6.1))[0]
        self.assertAlmostEqual(timing[1], 6.1)
        self.assertFalse(ref[1600:16000].any())
        np.testing.assert_array_equal(ref[16000:], audio)

    def test_filtered_echo_and_independent_overlapping_speaker(self):
        rng=np.random.default_rng(8)
        voice=rng.normal(0,2000,(48000,1)).astype(np.int16)
        other=rng.normal(0,130,(48000,1)).astype(np.int16)
        heard=(.73*voice+.27*np.roll(voice,1,axis=0)+other).astype(np.int16)
        cleaned=_subtract_spill(heard,voice,(1,4),(1,4),min_similarity=.4,playback=True)
        self.assertGreater(float(np.corrcoef(cleaned[:,0],other[:,0])[0,1]),.99)
        self.assertLess(float(np.mean(abs(cleaned.astype(float)-other))),5)
