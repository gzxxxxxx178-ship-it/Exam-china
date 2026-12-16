from datetime import datetime

from app.domain.enums import RecruitmentStatus


# 报名时间只能推导报名阶段，不能覆盖已经确认的考试、录用、取消等状态。
APPLICATION_STATES = {
    RecruitmentStatus.UNKNOWN,
    RecruitmentStatus.UPCOMING,
    RecruitmentStatus.OPEN,
    RecruitmentStatus.CLOSED,
}


def effective_status(
    status: RecruitmentStatus,
    start: datetime | None,
    end: datetime | None,
    now: datetime,
) -> RecruitmentStatus:
    if status not in APPLICATION_STATES:
        return status
    if end is not None and now > end:
        return RecruitmentStatus.CLOSED
    if start is not None and now < start:
        return RecruitmentStatus.UPCOMING
    if start is not None and end is not None:
        return RecruitmentStatus.OPEN
    return status
