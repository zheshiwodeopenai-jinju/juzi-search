"""No test registers, runs or deletes a Windows task."""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import sync_schedule as schedule


@unittest.skipUnless(os.name == "nt", "Windows Task Scheduler")
class ScheduleTests(unittest.TestCase):
    def test_source_command_quotes_script_path(self):
        with patch.object(sys, "frozen", False, create=True), \
                patch.object(schedule, "__file__", r"C:\临时 目录\sync_schedule.py"):
            exe, args, cwd = schedule._command()
        self.assertEqual(Path(exe).name, "pythonw.exe")
        self.assertEqual(args, r'"C:\临时 目录\main.py" --sync')
        self.assertEqual(cwd, r"C:\临时 目录")

    def test_frozen_command_uses_separate_path_and_arguments(self):
        path = r"C:\设计 & 搜索\桔子搜索.exe"
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", path):
            self.assertEqual(schedule._command(), (path, "--sync", r"C:\设计 & 搜索"))

    @patch.object(subprocess, "run")
    def test_success_and_removal_pass_only_environment_data(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout=b"OK\r\n")
        self.assertEqual(schedule.ensure_schedule(), "")
        args, options = run.call_args
        self.assertEqual(options["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(options["env"]["JINJU_SYNC_MODE"], "ensure")
        self.assertNotIn(options["env"]["JINJU_SYNC_EXE"], args[0][-1])
        self.assertEqual(schedule.remove_schedule(), "")
        self.assertEqual(run.call_args.kwargs["env"]["JINJU_SYNC_MODE"], "remove")

    @patch.object(subprocess, "run")
    def test_errors_are_reported(self, run):
        for code, message in [(b"80070005", "权限"), (b"CONFLICT", "同名"), (b"", "服务")]:
            run.return_value = subprocess.CompletedProcess([], 1, stdout=code)
            self.assertIn(message, schedule.remove_schedule())
        run.side_effect = subprocess.TimeoutExpired("powershell", 20)
        self.assertIn("超时", schedule.remove_schedule())

    def test_windows_in_memory_definition(self):
        # Parse the full script as inert text. Only build a COM object in memory.
        test = r"""
        $syntaxErrors = $null
        $null = [System.Management.Automation.Language.Parser]::ParseInput(
            $env:JINJU_TEST_SCRIPT, [ref]$null, [ref]$syntaxErrors)
        if ($syntaxErrors) { throw $syntaxErrors }
        $start = '2040-08-08T12:30:00'
        """
        # Build a previous installation in memory. Its trigger must survive the
        # second definition, while its action and visible title are replaced.
        previous = r"""
        $task.RegistrationInfo.Description = '设计文件搜索 · 每 12 小时增量更新本机文件库'
        $run.Path = 'C:\设计文件搜索\设计文件搜索.exe'
        $run.WorkingDirectory = 'C:\设计文件搜索'
        $old = [pscustomobject]@{ Enabled = $true; Definition = $task }
        $start = $null
        """
        script = (schedule._CONNECT + test + schedule._DEFINITION + previous +
                  schedule._CHECK_EXISTING + schedule._DEFINITION) + r"""
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
        $task.XmlText
        """
        self.assertNotIn("RegisterTask", script)
        self.assertNotIn("DeleteTask", script)
        exe = r"C:\中文 & 空格\桔子搜索.exe"
        env = dict(os.environ, JINJU_TEST_SCRIPT=schedule._SCRIPT, JINJU_SYNC_EXE=exe,
                   JINJU_SYNC_ARGS="--sync", JINJU_SYNC_DIR=str(Path(exe).parent))
        completed = subprocess.run(
            [schedule._POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
            env=env, check=True, capture_output=True, timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        task = ElementTree.fromstring(completed.stdout.decode("utf-8"))
        for key, expected in {
            "Description": "桔子搜索 · 每 12 小时增量更新本机文件库",
            "Source": "JinjuDesignSearch",
            "Interval": "PT12H", "StartBoundary": "2040-08-08T12:30:00",
            "RunLevel": "LeastPrivilege", "LogonType": "InteractiveToken",
            "MultipleInstancesPolicy": "IgnoreNew", "WakeToRun": "false",
            "StartWhenAvailable": "true", "Hidden": "false",
            "Command": exe, "Arguments": "--sync", "WorkingDirectory": str(Path(exe).parent),
        }.items():
            self.assertEqual(task.findtext(".//{*}" + key), expected, key)
        self.assertIsNone(task.find(".//{*}Repetition/{*}Duration"))
        self.assertIn("Now.AddHours(12)", schedule._SCRIPT)
