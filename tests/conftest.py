"""Shared fixtures: everything here runs on the sample project that evcosim/demo.py builds."""
import pytest

from evcosim import Project, Rig, demo


@pytest.fixture(scope="session")
def sample_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("sample") / "sample.ucjp"
    path.write_bytes(demo.build().ucjp())
    return path


@pytest.fixture(scope="session")
def sample(sample_path):
    return Project(sample_path)


@pytest.fixture
def rig(sample):
    """The sample program, powered up on the plant its own configuration describes."""
    return Rig(sample)
