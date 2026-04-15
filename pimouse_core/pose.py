import math
from dataclasses import dataclass


@dataclass
class Pose2D:
    x_m: float = 0.0
    y_m: float = 0.0
    theta_rad: float = 0.0

    def integrate_body_delta(self, dx_m: float, dy_m: float, dtheta_rad: float):
        c = math.cos(self.theta_rad)
        s = math.sin(self.theta_rad)
        self.x_m += c * dx_m - s * dy_m
        self.y_m += s * dx_m + c * dy_m
        self.theta_rad = _wrap_pi(self.theta_rad + dtheta_rad)


def _wrap_pi(a: float) -> float:
    a = (a + math.pi) % (2.0 * math.pi) - math.pi
    return a

