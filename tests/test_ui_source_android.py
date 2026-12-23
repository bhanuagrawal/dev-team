"""Regression test: ActivityLifecycleCallbacks parameter types are not UI declarations."""
import unittest

from team import code_tests


class AndroidUiSourceClassificationTest(unittest.TestCase):
    def test_activity_parameter_is_not_ui_source(self):
        src = (
            "object AndroidGoogleSignIn : NativeGoogleSignInProvider {\n"
            "    override fun onActivityResumed(activity: Activity) {}\n"
            "}\n"
        )
        self.assertFalse(code_tests.is_ui_source("composeApp/src/androidMain/kotlin/a/Foo.kt", src))

    def test_activity_subclass_is_ui_source(self):
        src = "class MainActivity : ComponentActivity() {}"
        self.assertTrue(code_tests.is_ui_source("composeApp/src/androidMain/kotlin/a/MainActivity.kt", src))

    def test_composable_is_ui_source(self):
        src = "@Composable fun Foo() {}"
        self.assertTrue(code_tests.is_ui_source("composeApp/src/commonMain/kotlin/a/Foo.kt", src))


if __name__ == "__main__":
    unittest.main()
