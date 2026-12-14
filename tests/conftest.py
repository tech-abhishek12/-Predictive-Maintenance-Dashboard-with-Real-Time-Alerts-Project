import pytest

from pdm.config import AlertSettings
from pdm.model import FailureModel
from pdm.train import train_model


@pytest.fixture(scope="session")
def model() -> FailureModel:
    """A small but real model, trained once for all tests."""
    return train_model(machines=20, days=40, alert_settings=AlertSettings())
