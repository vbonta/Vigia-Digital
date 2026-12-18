"""Quién puede ver qué.

Las reglas salen de los roles del reino (infra/dev/keycloak/realm-vigia.json):

- personal, jefatura y coordinación trabajan en SUS unidades: las que Keycloak pone en el
  token como grupos /unidades/<id>. Una persona de Salud Mental no ve otra unidad.
- calidad analiza casos de todo el hospital (para los planes de mejora).
- informática ve los equipos de todo el hospital, pero nunca datos clínicos: las
  funciones que entregan alertas o pacientes deben pedir un rol clínico explícito.

Un rol sin unidad asignada no da acceso a ninguna unidad, salvo los de todo el hospital.
"""

from vigia_central.auth import Principal, Role

UNIT_ROLES = frozenset({Role.STAFF, Role.SHIFT_LEAD, Role.COORDINATION})
HOSPITAL_WIDE_ROLES = frozenset({Role.QUALITY, Role.IT})
CLINICAL_ROLES = frozenset({Role.STAFF, Role.SHIFT_LEAD, Role.COORDINATION, Role.QUALITY})
ROSTER_ROLES = frozenset({Role.SHIFT_LEAD, Role.COORDINATION})


def visible_units(principal: Principal, hospital_units: list[str]) -> list[str]:
    """Unidades del hospital que esta persona puede ver, en el orden de la configuración."""
    if principal.roles & HOSPITAL_WIDE_ROLES:
        return list(hospital_units)
    if principal.roles & UNIT_ROLES:
        mine = set(principal.units)
        return [unit for unit in hospital_units if unit in mine]
    return []


def can_see_unit(principal: Principal, unit: str, hospital_units: list[str]) -> bool:
    return unit in visible_units(principal, hospital_units)


def can_see_clinical(principal: Principal, unit: str, hospital_units: list[str]) -> bool:
    """Alertas, incidentes y pacientes de una unidad. Informática nunca."""
    if not principal.roles & CLINICAL_ROLES:
        return False
    if Role.QUALITY in principal.roles:
        return unit in hospital_units
    return unit in principal.units and unit in hospital_units


def can_see_roster(principal: Principal, unit: str, hospital_units: list[str]) -> bool:
    """Planilla y quién está de turno: los mismos roles que ven las alertas (calidad la
    necesita para analizar casos). Informática no la necesita para su trabajo."""
    return can_see_clinical(principal, unit, hospital_units)


def can_manage_roster(principal: Principal, unit: str) -> bool:
    """Planilla y turnos: jefatura o coordinación de esa misma unidad."""
    return bool(principal.roles & ROSTER_ROLES) and unit in principal.units


def can_see_changes(principal: Principal, unit: str, hospital_units: list[str]) -> bool:
    """Quién cambió qué en la planilla: quienes la manejan y calidad."""
    if Role.QUALITY in principal.roles:
        return unit in hospital_units
    return can_manage_roster(principal, unit) and unit in hospital_units


def can_act_on_alerts(principal: Principal, unit: str) -> bool:
    """Tomar y cerrar alertas desde la app: el personal de la unidad (personal, jefatura y
    coordinación). Calidad las ve para analizar, pero no las atiende."""
    return bool(principal.roles & UNIT_ROLES) and unit in principal.units
