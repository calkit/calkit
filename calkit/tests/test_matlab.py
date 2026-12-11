"""Tests for the ``calkit.matlab`` module."""

import datetime
import os
import shutil
from unittest import mock

import pytest

import calkit
import calkit.matlab
from calkit.matlab import (
    _detect_matlab_io_static,
    detect_matlab_command_io,
    detect_matlab_script_io,
    get_deps_from_matlab,
)


@pytest.mark.skipif(
    shutil.which("matlab") is None, reason="Test requires MATLAB installed"
)
def test_get_deps_from_matlab(tmp_dir):
    """Test getting dependencies from MATLAB using requiredFilesAndProducts."""
    # Create a parent MATLAB script that calls a child function
    child_content = """function matlab_child()
    disp('Hello from child function!');
end
"""
    parent_content = """matlab_child()
"""
    with open("matlab_child.m", "w") as f:
        f.write(child_content)
    with open("matlab_parent.m", "w") as f:
        f.write(parent_content)
    # Get dependencies for the parent script
    deps = get_deps_from_matlab("matlab_parent.m")
    # Should include only the child (not the script itself)
    assert "matlab_parent.m" not in deps
    assert "matlab_child.m" in deps
    # One in a subfolder, calling a function in another
    os.makedirs("scripts")
    os.makedirs("src")
    os.rename("matlab_child.m", os.path.join("src", "matlab_child.m"))
    os.rename("matlab_parent.m", os.path.join("scripts", "matlab_parent.m"))
    assert get_deps_from_matlab("scripts/matlab_parent.m") == [
        "src/matlab_child.m"
    ]
    # In a MATLAB environment, with only its folders, not the whole project
    with open("calkit.yaml", "w") as f:
        f.write(
            "environments:\n  ml:\n    kind: matlab\n    add_path: [src]\n"
        )
    os.makedirs("old")
    shutil.copy(os.path.join("src", "matlab_child.m"), "old")
    assert get_deps_from_matlab("scripts/matlab_parent.m", "ml") == [
        "src/matlab_child.m"
    ]
    # With a stage's folders too, which can be instead of the environment's
    os.makedirs(os.path.join("tests", "sub"))
    with open(os.path.join("tests", "sub", "helper.m"), "w") as f:
        f.write("function helper()\nend\n")
    with open(os.path.join("scripts", "both.m"), "w") as f:
        f.write("matlab_child()\nhelper()\n")
    assert sorted(get_deps_from_matlab("scripts/both.m", "ml", ["tests"])) == [
        "src/matlab_child.m",
        "tests/sub/helper.m",
    ]
    assert get_deps_from_matlab(
        "scripts/both.m", "ml", ["tests"], "ignore"
    ) == ["tests/sub/helper.m"]
    # Several files with MATLAB started once, each with its own
    with mock.patch(
        "calkit.matlab.subprocess.run", wraps=calkit.matlab.subprocess.run
    ) as run:
        found = calkit.matlab.get_deps_from_matlab_files(
            ["scripts/both.m", "scripts/matlab_parent.m"], "ml", ["tests"]
        )
    assert run.call_count == 1
    assert sorted(found["scripts/both.m"]) == [
        "src/matlab_child.m",
        "tests/sub/helper.m",
    ]
    assert found["scripts/matlab_parent.m"] == ["src/matlab_child.m"]
    # A class folder's method needs only what it calls, not what the
    # class's other methods do
    os.makedirs(os.path.join("src", "@Thing"))
    with open(os.path.join("src", "@Thing", "Thing.m"), "w") as f:
        f.write(
            "classdef Thing\n  methods\n    run(obj)\n    post(obj)\n  end\nend\n"
        )
    with open(os.path.join("src", "@Thing", "run.m"), "w") as f:
        f.write("function run(obj)\nmatlab_child()\nend\n")
    with open(os.path.join("src", "@Thing", "post.m"), "w") as f:
        f.write("function post(obj)\nhelper()\nend\n")
    found = calkit.matlab.get_deps_from_matlab_files(
        ["src/@Thing/run.m", "src/@Thing/post.m"], "ml", ["tests"]
    )
    assert "tests/sub/helper.m" not in found["src/@Thing/run.m"]
    assert "src/matlab_child.m" in found["src/@Thing/run.m"]
    assert "tests/sub/helper.m" in found["src/@Thing/post.m"]
    # Another kind of environment starts MATLAB in the project where that
    # is, and only files are kept of what it prints, e.g., not a warning
    with open("calkit.yaml", "a") as f:
        f.write("  box:\n    kind: docker\n    image: matlab\n")
    calls = []
    stdout = (
        "[Warning: startup]\n::calkit-deps-of::0\n"
        + os.path.abspath("src/matlab_child.m")
        + "\n[Warning: other]\nscripts/both.m\n"
    )

    def run(cmd, **kwargs):
        calls.append(cmd)
        return calkit.matlab.subprocess.CompletedProcess(cmd, 0, stdout, "")

    with mock.patch.object(calkit.matlab.subprocess, "run", side_effect=run):
        for environment in ["box", "_system"]:
            assert get_deps_from_matlab("scripts/both.m", environment) == [
                "src/matlab_child.m"
            ]
        stdout = "[Warning: startup]\n"
        assert get_deps_from_matlab("scripts/both.m", "box") == []
        # Static analysis finds too little to stand in for a stage's
        # inputs, so finding those can fail instead
        with pytest.raises(RuntimeError, match="Failed to run MATLAB"):
            calkit.matlab.get_deps_from_matlab_files(
                ["scripts/both.m"], "box", fallback=False
            )
        with pytest.raises(RuntimeError, match="Failed to run MATLAB"):
            calkit.matlab.detect_matlab_command_io(
                "matlab_child()", environment="box", fallback=False
            )
        # It names the file itself, so with no files, it didn't answer
        stdout = "::calkit-deps-of::0\n"
        assert get_deps_from_matlab("scripts/both.m", "box") == []
        with pytest.raises(RuntimeError, match="MATLAB listed no files"):
            calkit.matlab.get_deps_from_matlab_files(
                ["scripts/both.m"], "box", fallback=False
            )
    assert calls[0][:8] == [
        "calkit",
        "xenv",
        "-n",
        "box",
        "--no-check",
        "--",
        "matlab",
        "-batch",
    ]
    assert calls[1][:4] == ["matlab", "-sd", os.getcwd(), "-batch"]


@pytest.mark.skipif(
    shutil.which("matlab") is None, reason="Test requires MATLAB installed"
)
def test_detect_matlab_script_io(tmp_dir):
    """Test detection of inputs from MATLAB scripts."""
    # Create a parent MATLAB script that calls a child function
    child_content = """function matlab_child()
    disp('Hello from child function!');
end
"""
    parent_content = """matlab_child()
"""
    with open("matlab_child.m", "w") as f:
        f.write(child_content)
    with open("matlab_parent.m", "w") as f:
        f.write(parent_content)
    # Detect I/O for the parent script
    result = detect_matlab_script_io("matlab_parent.m")
    # Check detected inputs
    assert "matlab_parent.m" not in result["inputs"]
    assert "matlab_child.m" in result["inputs"]
    # MATLAB cannot detect outputs automatically
    assert result["outputs"] == []


@pytest.mark.skipif(
    shutil.which("matlab") is None, reason="Test requires MATLAB installed"
)
def test_detect_matlab_command_io(tmp_dir):
    """Test detection of inputs from MATLAB commands."""
    # Create a child function that the command will call
    child_content = """function matlab_child()
    disp('Hello from child function!');
end
"""
    with open("matlab_child.m", "w") as f:
        f.write(child_content)
    # Test command detection
    command = "matlab_child(); disp('Done');"
    result = detect_matlab_command_io(command)
    # Check detected inputs (should include the child function)
    assert "matlab_child.m" in result["inputs"]
    # MATLAB cannot detect outputs automatically
    assert result["outputs"] == []
    # Ensure temp file was cleaned up
    temp_files = [f for f in os.listdir(".") if f.endswith(".m")]
    assert len(temp_files) == 1  # Only matlab_child.m should remain
    assert "matlab_child.m" in temp_files


def test_get_deps_from_matlab_fallback(tmp_dir):
    """Test that get_deps_from_matlab uses static fallback when MATLAB unavailable."""
    # Create a dummy .m file
    with open("script.m", "w") as f:
        f.write("disp('hello');")
    # Try to get deps with a non-existent environment
    # This should fail and fall back to static analysis
    deps = get_deps_from_matlab("script.m", environment="nonexistent-env")
    # Should fall back to static analysis (no dependencies)
    assert deps == []
    # Octave, which can't, isn't asked
    with open("calkit.yaml", "w") as f:
        f.write("environments:\n  oct:\n    kind: octave\n")
    with mock.patch.object(
        calkit.matlab.subprocess, "run", side_effect=AssertionError
    ):
        assert get_deps_from_matlab("script.m", environment="oct") == []


def test_detect_matlab_script_io_fallback(tmp_dir):
    """Test that MATLAB script detection returns fallback when MATLAB unavailable."""
    # Create a dummy .m file
    with open("script.m", "w") as f:
        f.write("disp('hello');")
    # Try to detect with a non-existent environment
    result = detect_matlab_script_io("script.m", environment="nonexistent-env")
    # Should fall back to no dependencies
    assert result["inputs"] == []
    assert result["outputs"] == []


def test_detect_matlab_command_io_fallback(tmp_dir):
    """Test that MATLAB command detection uses static analysis fallback."""
    # Create a file that the command will reference
    with open("data.csv", "w") as f:
        f.write("col1,col2\n1,2\n")
    # Try to detect with a non-existent environment (forces fallback)
    command = "data = readtable('data.csv'); writetable(data, 'output.csv');"
    result = detect_matlab_command_io(command, environment="nonexistent-env")
    # Should detect I/O via static analysis
    assert "data.csv" in result["inputs"]
    assert "output.csv" in result["outputs"]


def test_detect_matlab_io_static(tmp_dir):
    """Test static analysis of MATLAB code."""
    # Test various I/O operations
    code = """
    % Load data
    data = load('input.mat');
    table = readtable('data.csv');
    img = imread('image.png');

    % Save results
    save('output.mat', 'results');
    writetable(table, 'results.csv');
    imwrite(processed, 'processed.png');

    % Graphics
    saveas(gcf, 'figure.png');
    exportgraphics(gca, 'plot.pdf');
    """
    result = _detect_matlab_io_static(code)
    # Check inputs
    assert "input.mat" in result["inputs"]
    assert "data.csv" in result["inputs"]
    assert "image.png" in result["inputs"]
    # Check outputs
    assert "output.mat" in result["outputs"]
    assert "results.csv" in result["outputs"]
    assert "processed.png" in result["outputs"]
    assert "figure.png" in result["outputs"]
    assert "plot.pdf" in result["outputs"]


def test_detect_matlab_io_static_with_run(tmp_dir):
    """Test static analysis detects run() calls."""
    # Create child script
    with open("helper.m", "w") as f:
        f.write("disp('helper');")
    code = """
    run('helper.m');
    disp('main');
    """
    result = _detect_matlab_io_static(code, ".")
    # Should detect helper.m as input
    assert "helper.m" in result["inputs"]


def test_detect_matlab_io_static_comments(tmp_dir):
    """Test that comments are properly removed during static analysis."""
    code = """
    % load('commented_input.txt');
    %{
    This is a block comment
    load('block_commented.mat');
    %}
    load('actual_input.mat');  % This is real
    """
    result = _detect_matlab_io_static(code)
    # Should only detect the non-commented load
    assert "actual_input.mat" in result["inputs"]
    assert "commented_input.txt" not in result["inputs"]
    assert "block_commented.mat" not in result["inputs"]


def test_detect_matlab_io_static_audio_video(tmp_dir):
    """Test static analysis detects audio and video I/O."""
    code = """
    [audio, fs] = audioread('sound.wav');
    video = VideoReader('movie.mp4');
    audiowrite('output.wav', audio, fs);
    v = VideoWriter('output.avi');
    """
    result = _detect_matlab_io_static(code)
    # Check inputs
    assert "sound.wav" in result["inputs"]
    assert "movie.mp4" in result["inputs"]
    # Check outputs
    assert "output.wav" in result["outputs"]
    assert "output.avi" in result["outputs"]


def test_detect_matlab_script_io_static_fallback(tmp_dir):
    """Test that script detection uses static analysis when MATLAB unavailable."""
    # Create a MATLAB script with I/O operations
    script_content = """
    data = load('input.mat');
    save('output.mat', 'data');
    """
    with open("script.m", "w") as f:
        f.write(script_content)
    # Detect with non-existent environment (forces static analysis)
    result = detect_matlab_script_io("script.m", environment="nonexistent-env")
    # Should include detected I/O but not the script itself
    assert "script.m" not in result["inputs"]
    assert "input.mat" in result["inputs"]
    assert "output.mat" in result["outputs"]


def test_find_installs(tmp_dir, monkeypatch):
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, os.getcwd())
    real_glob = calkit.matlab.glob.glob
    releases_dir = os.path.join(calkit.matlab.get_store_dir(), "releases")
    for release in ["R2024b", "R2025b"]:
        root = os.path.join(releases_dir, release)
        os.makedirs(os.path.join(root, "appdata", "products"))
        with open(os.path.join(root, "VersionInfo.xml"), "w") as f:
            f.write(f"<x>\n  <release>{release}</release>\n</x>\n")
    for fname in [
        "MATLAB 25.2 common.xml",
        "Optimization Toolbox 25.2 common.xml",
        "Optimization Toolbox 25.2 maca64.xml",
        "Statistics and Machine Learning Toolbox 25.2 common.xml",
        "notes.txt",
    ]:
        open(
            os.path.join(releases_dir, "R2025b", "appdata", "products", fname),
            "w",
        ).close()
    monkeypatch.setattr(
        calkit.matlab.glob,
        "glob",
        lambda p: real_glob(p) if p.startswith(releases_dir) else [],
    )
    monkeypatch.setattr(calkit.matlab.shutil, "which", lambda name: None)
    installs = calkit.matlab.find_installs()
    assert installs == {
        "R2025b": os.path.join(releases_dir, "R2025b"),
        "R2024b": os.path.join(releases_dir, "R2024b"),
    }
    assert calkit.matlab.find_root() == installs["R2025b"]
    assert calkit.matlab.find_root("R2024b") == installs["R2024b"]
    assert calkit.matlab.get_installed_products(installs["R2025b"]) == {
        "MATLAB",
        "Optimization_Toolbox",
        "Statistics_and_Machine_Learning_Toolbox",
    }
    with pytest.raises(ValueError, match="MATLAB R2023a isn't installed") as e:
        calkit.matlab.find_root("R2023a", ["Simulink"])
    # A release goes into Calkit's store, where it's looked for
    release_dir = os.path.join(releases_dir, "R2023a")
    assert (
        f'mpm install --release=R2023a --destination="{release_dir}" '
        "--products MATLAB Simulink"
    ) in str(e.value)
    assert calkit.matlab.get_mpm_args("R2023a", ["Simulink"], None) == [
        "install",
        "--release=R2023a",
        f"--destination={release_dir}",
        "--products",
        "MATLAB",
        "Simulink",
    ]
    # One on the PATH comes first
    bin_dir = os.path.join(installs["R2024b"], "bin")
    os.makedirs(bin_dir)
    monkeypatch.setattr(
        calkit.matlab.shutil,
        "which",
        lambda name: os.path.join(bin_dir, name) if name == "matlab" else None,
    )
    assert calkit.matlab.find_root() == installs["R2024b"]
    assert calkit.matlab.get_path_root() == installs["R2024b"]
    assert calkit.matlab.get_version(installs["R2024b"]) is None
    # Run with a licensing launcher only where it's beside MATLAB
    monkeypatch.delenv("MLM_LICENSE_TOKEN", raising=False)
    cmd = calkit.matlab.get_run_cmd(installs["R2024b"], "disp(1)", wdir="sub")
    assert cmd == [
        calkit.matlab.get_exe_path(installs["R2024b"]),
        "-sd",
        os.path.abspath("sub"),
        "-noFigureWindows",
        "-batch",
        "disp(1)",
    ]
    monkeypatch.setattr(
        calkit.matlab.shutil, "which", lambda name: os.path.join(bin_dir, name)
    )
    # MathWorks' run actions' launcher licenses a public project, and
    # matlab-batch needs a batch licensing token
    assert calkit.matlab.get_run_cmd(installs["R2024b"], "disp(1)") == [
        os.path.join(bin_dir, "run-matlab-command"),
        "disp(1)",
    ]
    monkeypatch.setenv("MLM_LICENSE_TOKEN", "token")
    assert calkit.matlab.get_run_cmd(installs["R2024b"], "disp(1)") == [
        os.path.join(bin_dir, "matlab-batch"),
        "disp(1)",
    ]
    monkeypatch.setattr(
        calkit.matlab.shutil,
        "which",
        lambda name: (
            None if name == "matlab-batch" else os.path.join(bin_dir, name)
        ),
    )
    assert calkit.matlab.get_run_cmd(installs["R2024b"], "disp(1)")[0] == (
        calkit.matlab.get_exe_path(installs["R2024b"])
    )
    monkeypatch.setattr(
        calkit.matlab.shutil, "which", lambda name: os.path.join(bin_dir, name)
    )
    assert calkit.matlab.get_run_cmd(installs["R2025b"], "disp(1)")[0] == (
        calkit.matlab.get_exe_path(installs["R2025b"])
    )
    # Newest first across places, not within each, after the one on the PATH
    other_root = os.path.join(os.getcwd(), "elsewhere", "R2026a")
    os.makedirs(other_root)
    with open(os.path.join(other_root, "VersionInfo.xml"), "w") as f:
        f.write("<x>\n  <release>R2026a</release>\n</x>\n")
    calls = []
    monkeypatch.setattr(
        calkit.matlab.glob,
        "glob",
        lambda p: (
            real_glob(p)
            if p.startswith(releases_dir)
            else ([other_root] if not calls and not calls.append(p) else [])
        ),
    )
    assert list(calkit.matlab.find_installs()) == [
        "R2024b",
        "R2026a",
        "R2025b",
    ]
    monkeypatch.setattr(calkit.matlab.shutil, "which", lambda name: None)
    calls.clear()
    assert list(calkit.matlab.find_installs()) == [
        "R2026a",
        "R2025b",
        "R2024b",
    ]
    # One that has to be asked its release, e.g., a wrapper script, is
    # asked once, until it changes or the cache isn't to be used
    wrapper = os.path.join(os.getcwd(), "wrapper", "bin", "matlab")
    os.makedirs(os.path.dirname(wrapper))
    with open(wrapper, "w") as f:
        f.write("#!/bin/sh\n")
    asked = []
    stdout = "2024b\n"

    def run(cmd, **kwargs):
        asked.append(cmd)
        return calkit.matlab.subprocess.CompletedProcess(cmd, 0, stdout, "")

    monkeypatch.setattr(calkit.matlab.subprocess, "run", run)
    assert calkit.matlab.ask_release(wrapper) == "R2024b"
    assert calkit.matlab.ask_release(wrapper) == "R2024b"
    assert len(asked) == 1
    assert asked[0][0] == wrapper
    stdout = "2025a\n"
    assert calkit.matlab.ask_release(wrapper) == "R2024b"
    assert calkit.matlab.ask_release(wrapper, use_cache=False) == "R2025a"
    assert calkit.matlab.ask_release(wrapper) == "R2025a"
    assert len(asked) == 2
    with open(wrapper, "a") as f:
        f.write("exec /opt/matlab/bin/matlab\n")
    stdout = "2025b\n"
    assert calkit.matlab.ask_release(wrapper) == "R2025b"
    assert len(asked) == 3
    # No answer isn't kept, e.g., with no license right now
    stdout = "License checkout failed\n"
    assert calkit.matlab.ask_release(wrapper, use_cache=False) is None
    stdout = "2025b\n"
    assert calkit.matlab.ask_release(wrapper) == "R2025b"
    assert len(asked) == 4


def test_release_specs(tmp_dir, monkeypatch):
    m = calkit.matlab
    # Written as MathWorks writes releases
    assert m.normalize_release_spec("r2025B") == "R2025b"
    assert m.normalize_release_spec(" >= r2023b , <R2026A") == (
        ">=R2023b,<R2026a"
    )
    assert m.normalize_release_spec(["==R2024b", ">R2025a"]) == [
        "R2024b",
        ">R2025a",
    ]
    assert m.format_release_spec(["R2024b", ">=R2025b"]) == (
        "R2024b or >=R2025b"
    )
    for bad in ["2025", ">=R2025c", "R2025b;", "=>R2025b", []]:
        with pytest.raises(ValueError):
            m.normalize_release_spec(bad)
    # Which releases are allowed
    cases = [
        ("R2025b", "R2025b", True),
        ("R2025a", "R2025b", False),
        ("R2025b", ">=R2023b,<R2026a", True),
        ("R2026a", ">=R2023b,<R2026a", False),
        ("R2023a", ">=R2023b,<R2026a", False),
        ("R2024b", "!=R2024b", False),
        ("R2019a", ["R2019a", ">R2025a"], True),
        ("R2025a", ["R2019a", ">R2025a"], False),
        ("r2025B", "<=R2025b", True),
    ]
    for release, spec, allowed in cases:
        assert m.release_matches(release, spec) is allowed, (release, spec)
    assert m.get_exact_release("==r2024b") == "R2024b"
    assert m.get_exact_release(["R2024b"]) == "R2024b"
    assert m.get_exact_release(">=R2024b") is None
    assert m.get_exact_release(["R2024b", "R2025a"]) is None
    releases = ["R2023b", "R2025a", "R2024b"]
    assert m.select_release(">=R2024a", releases) == "R2025a"
    assert m.select_release("<R2025a", releases) == "R2024b"
    assert m.select_release(">R2025a", releases) is None
    # Those mpm can install, each out once its month comes
    known = m.get_known_releases(datetime.date(2026, 9, 30))
    assert known[:3] == ["R2026a", "R2025b", "R2025a"]
    assert known[-1] == "R2017b"
    assert m.get_known_releases(datetime.date(2026, 10, 1))[0] == "R2026b"
    assert m.get_known_releases(datetime.date(2026, 3, 1))[0] == "R2025b"
    # The newest installed is found, and one is offered where none is
    monkeypatch.setattr(
        m, "get_known_releases", lambda: ["R2026a", "R2025b", "R2025a"]
    )
    roots = {}
    for release in ["R2024b", "R2023b"]:
        roots[release] = os.path.join(os.getcwd(), release)
        os.makedirs(os.path.join(roots[release], "appdata", "products"))
        open(
            os.path.join(
                roots[release], "appdata", "products", "MATLAB 1 common.xml"
            ),
            "w",
        ).close()
    monkeypatch.setattr(m, "find_installs", lambda: dict(roots))
    monkeypatch.setattr(m, "get_release", lambda root: os.path.basename(root))
    monkeypatch.setattr(m, "get_product_names", lambda release: None)
    assert m.find_root(">=R2023b") == roots["R2024b"]
    assert m.find_root(["R2023b", ">R2025a"]) == roots["R2023b"]
    with pytest.raises(ValueError) as e:
        m.find_root(">=R2025a,<R2026a", ["Simulink"])
    release_dir = os.path.join(m.get_store_dir(), "releases", "R2025b")
    assert str(e.value).startswith(
        "No MATLAB >=R2025a,<R2026a is installed; install one with "
        f'\'mpm install --release=R2025b --destination="{release_dir}" '
        "--products MATLAB Simulink'"
    )
    with pytest.raises(ValueError, match="No MATLAB release is >R2030a"):
        m.find_root(">R2030a")
    assert m.check_install("<R2025a", []) == roots["R2024b"]
    offered = []
    monkeypatch.setattr(
        m,
        "install_with_mpm",
        lambda release, products, root: bool(offered.append(release)),
    )
    with pytest.raises(ValueError, match="No MATLAB >=R2025a is installed"):
        m.check_install(">=R2025a", [], interactive=True)
    assert offered == ["R2026a"]


def test_check_products(tmp_dir, monkeypatch):
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, os.getcwd())
    requested = []

    class Response:
        text = (
            "# Products\n#product.MATLAB\n#product.Optimization_Toolbox\n"
            "#product.Statistics_and_Machine_Learning_Toolbox\n"
        )

        def raise_for_status(self):
            pass

    def get(url, timeout):
        requested.append(url)
        return Response()

    monkeypatch.setattr("requests.get", get)
    # Downloaded once, from MathWorks' list for the release
    assert calkit.matlab.get_product_names("R2025b") == {
        "MATLAB",
        "Optimization_Toolbox",
        "Statistics_and_Machine_Learning_Toolbox",
    }
    calkit.matlab.get_product_names("R2025b")
    assert requested == [
        "https://raw.githubusercontent.com/mathworks-ref-arch/"
        "matlab-dockerfile/main/mpm-input-files/R2025b/mpm-input-r2025b.txt"
    ]
    # Written as MathWorks does, in any case, with spaces or underscores
    products = calkit.matlab.normalize_products(
        ["optimization toolbox", "Statistics_and_Machine_Learning_Toolbox"]
    )
    assert calkit.matlab.check_products(products, "R2025b") == [
        "Optimization_Toolbox",
        "Statistics_and_Machine_Learning_Toolbox",
    ]
    # One the release doesn't have is said, with what it's closest to
    with pytest.raises(ValueError) as e:
        calkit.matlab.check_products(["Optimisation_Toolbox"], "R2025b")
    assert str(e.value) == (
        "'Optimisation Toolbox' isn't a MATLAB R2025b product; did you mean "
        "'Optimization Toolbox'?"
    )
    # Not checked without a release or a list, e.g., offline
    assert calkit.matlab.check_products(["Nope"], None) == ["Nope"]

    def fail(url, timeout):
        import requests

        raise requests.ConnectionError()

    monkeypatch.setattr("requests.get", fail)
    assert calkit.matlab.get_product_names("R2024b") is None
    assert calkit.matlab.check_products(["Nope"], "R2024b") == ["Nope"]
    # And not fetched when there are none to check
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: 1 / 0)
    assert calkit.matlab.check_products([], "R2023a") == []
