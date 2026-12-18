# Добавление Cisco Catalyst C9200L-24P-4G-E

**Обе модели подключаем по Telnet к `poe_switch_host:23`.** На Cisco предварительно проверить, что [линии VTY разрешают Telnet](https://www.cisco.com/c/en/us/td/docs/switches/lan/catalyst9200/software/release/17-14/configuration_guide/sys_mgmt/b_1714_sys_mgmt_9200_cg/line_auto_consolidation.pdf#page=5). Использовать изолированную сеть стенда, поскольку Telnet передаёт пароли открытым текстом.

После входа на Cisco при приглашении `Switch>` выполнить `enable` и при запросе передать отдельный пароль. Если уже получено `Switch#`, пропустить `enable`. В обоих случаях выполнить `terminal length 0` в режиме `#`.

## Команды для порта 7

Пример для участника стека № 1. Для другого номера заменить первую цифру в `1/0/7`.

| Действие | SNR-S5311G-48TX-POE | Cisco IOS XE |
|---|---|---|
| Войти в конфигурацию | `config` | `configure terminal` |
| Выбрать порт | `int eth1/0/7` | `interface GigabitEthernet1/0/7` |
| Разрешить PoE | `power inline enable` | `power inline auto` |
| Отключить PoE | `no power inline enable` | `power inline never` |
| Проверить линк | `show interface ethernet status` → `UP/UP` | `show interfaces status` → `connected` |
| Прочитать MAC | `show mac-address-table interface eth1/0/7` | `show mac address-table dynamic interface Gi1/0/7` |

**Ограничение.** Если подключённое устройство, получающее питание, произведено Cisco, [Cisco предписывает не применять `power inline never`](https://www.cisco.com/c/en/us/td/docs/switches/lan/catalyst9200/software/release/17-15/configuration_guide/int_hw/b_1715_int_and_hw_9200_cg/configuring_poe.html) из-за риска `err-disabled`. Пример ниже рассчитан на совместимую нагрузку и порт без индивидуальных ограничений мощности.

## Один цикл PoE на Cisco

| Режим CLI | Снять питание | Вернуть питание после паузы |
|---|---|---|
| `Switch#` | `configure terminal` | `configure terminal` |
| `Switch(config)#` | `interface Gi1/0/7` | `interface Gi1/0/7` |
| `Switch(config-if)#` | `power inline never` | `power inline auto` |
| `Switch(config-if)#` | `end` | `end` |
| `Switch#` | `show power inline` → `Oper: off` | `show power inline` → `Oper: on` |

Читать каждый столбец сверху вниз. После подтверждения `off` выдержать `power_off_duration` (10 с). Режим `auto` разрешает питание. Дождаться `on` для `Gi1/0/7` с тайм-аутом, дать устройству загрузиться (`power_on_duration`, 70 с) и проверить линк. [Описание полей Admin и Oper](https://www.cisco.com/c/en/us/td/docs/switches/lan/catalyst9200/software/release/17-15/command_reference/b_1715_9200_cr/interface_and_hardware_commands.html).

## План работ

1. В `main.py` добавить выбор SNR (48 портов) или Cisco (24 порта без SFP). Старые настройки открывать как SNR.
2. На базе `TelnetSNRController` выделить общий Telnet-клиент. Вход, команды и разбор ответов оставить в драйверах SNR и Cisco. Нормализовать MAC Cisco перед расчётом серийного номера. Сохранить общий цикл, три попытки поиска MAC, CSV и `bad_devices`.
3. Проверить две итерации на одном порту, затем на группе. Для восстановления MAC через `device_default_ip` отдельно проверить влияние `shutdown` на PoE и возврат исходных состояний при Stop. До проверки отключить эту процедуру на Cisco.

[Подробный план и критерии приёмки](cisco-c9200l-plan.md)
