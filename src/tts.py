from jnius import autoclass, PythonJavaClass, java_method
import os
import time
import threading

# Android classes
Locale = autoclass("java.util.Locale")
TextToSpeech = autoclass("android.speech.tts.TextToSpeech")
JavaString = autoclass("java.lang.String")
Bundle = autoclass("android.os.Bundle")
HashMap = autoclass("java.util.HashMap")
BuildVersion = autoclass("android.os.Build$VERSION")


class _InitListener(PythonJavaClass):
    __javainterfaces__ = ["android/speech/tts/TextToSpeech$OnInitListener"]
    __javacontext__ = "app"

    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    @java_method("(I)V")
    def onInit(self, status):
        self.owner.status = status
        self.owner._initialized.set()


def _get_context():
    """
    Get the current Flet Android activity context.

    TextToSpeech works with an Activity context, and Flet exposes its
    activity host class through MAIN_ACTIVITY_HOST_CLASS_NAME. Fall back
    to the application context for background/non-UI entry points.
    """

    host_class_name = os.environ.get("MAIN_ACTIVITY_HOST_CLASS_NAME")
    if host_class_name:
        try:
            activity_host = autoclass(host_class_name)
            activity = activity_host.mActivity
            if activity is not None:
                return activity, f"flet-activity:{host_class_name}"
        except Exception as exc:
            print(f"TTS Flet activity unavailable: {exc}")

    try:
        ActivityThread = autoclass("android.app.ActivityThread")
        app = ActivityThread.currentApplication()

        if app is not None:
            context = app.getApplicationContext()
            if context is not None:
                return context, "application-context"

    except Exception as e:
        print(f"TTS ActivityThread context unavailable: {e}")

    raise RuntimeError("No Android context available for TTS")


class TTS:
    """
    Reliable Android Text-to-Speech wrapper.

    Designed for both:
      1. Manual voice tests while the app is open.
      2. Scheduled timetable alarms after Android wakes the app.
    """

    def __init__(self):
        self.context, self.context_source = _get_context()

        self.status = None
        self.ready = False
        self.error = None
        self._tts = None
        self._initialized = threading.Event()
        self._listener = _InitListener(self)

        print(
            f"TTS: Creating Android TextToSpeech "
            f"(context={self.context_source})"
        )

        self._create_tts()

    def _create_tts(self):
        """
        Create the Android TextToSpeech engine.
        """

        try:
            self._tts = TextToSpeech(
                self.context,
                self._listener,
            )

            print("TTS: Android TextToSpeech object created.")

        except Exception as e:
            self._tts = None
            self.error = str(e)

            print(
                f"TTS: Failed to create TextToSpeech: {e}"
            )

    def wait_ready(self, timeout=8):
        """
        Wait until Android TTS is initialized and a usable
        English language is available.

        Returns:
            True  -> ready
            False -> failed
        """

        if self._tts is None:
            self.error = "TextToSpeech engine was not created."
            return False

        print("TTS: Waiting for Android TTS to become ready...")
        if not self._initialized.wait(timeout):
            self.error = "Timed out waiting for the Android TTS engine."
            return False

        for locale in (Locale("en", "KE"), Locale.UK, Locale.US, Locale.getDefault()):
            try:
                status = self._tts.setLanguage(locale)
                if status >= 0:
                    self.status = status
                    self.ready = True
                    self.error = None
                    self._configure_voice()
                    print(f"TTS: Ready using {locale}.")
                    return True
            except Exception as exc:
                self.error = str(exc)

        self.ready = False

        print(
            f"TTS: Timed out waiting for TTS. "
            f"status={self.status}, "
            f"error={self.error}"
        )

        return False

    def _configure_voice(self):
        """
        Configure speech characteristics.

        This is deliberately done after the language has been
        successfully selected.
        """

        try:
            # Natural speaking speed.
            self._tts.setSpeechRate(0.95)

        except Exception as e:
            print(
                f"TTS: Could not set speech rate: {e}"
            )

    def speak(self, text):
        """
        Speak text immediately.

        Returns:
            True  -> Android accepted the speech request.
            False -> failed.
        """

        if self._tts is None:
            self.error = "TTS engine is not available."
            print("TTS: Engine unavailable.")
            return False

        if not self.ready:
            print(
                f"TTS: Not ready. "
                f"status={self.status}, "
                f"error={self.error}"
            )
            return False

        try:
            text = str(text).strip()

            if not text:
                self.error = "Empty speech text."
                print("TTS: Empty speech text.")
                return False

            print(
                f"TTS: Speaking scheduled message: {text}"
            )

            java_text = JavaString(text)

            utterance_id = JavaString(f"lesson_alert_{int(time.time() * 1000)}")
            if BuildVersion.SDK_INT >= 21:
                params = Bundle()
                result = self._tts.speak(
                    java_text, TextToSpeech.QUEUE_FLUSH, params, utterance_id
                )
            else:
                params = HashMap()
                params.put(
                    TextToSpeech.Engine.KEY_PARAM_UTTERANCE_ID, utterance_id
                )
                result = self._tts.speak(
                    java_text, TextToSpeech.QUEUE_FLUSH, params
                )

            print(
                f"TTS: Android speak() returned {result}"
            )

            if result == TextToSpeech.SUCCESS:
                self.error = None
                return True

            self.error = (
                f"Android TTS speak returned error code "
                f"{result}"
            )

            return False

        except Exception as e:
            self.error = str(e)

            print(
                f"TTS: speak() exception: {e}"
            )

            return False

    def stop(self):
        """
        Stop current speech.
        """

        try:
            if self._tts is not None:
                self._tts.stop()

        except Exception as e:
            print(
                f"TTS: stop error: {e}"
            )

    def shutdown(self):
        """
        Release Android TTS resources.
        """

        try:
            if self._tts is not None:
                self._tts.stop()
                self._tts.shutdown()

        except Exception as e:
            print(
                f"TTS: shutdown error: {e}"
            )

        finally:
            self._tts = None
            self.ready = False
