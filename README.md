# PoE Ethernet Test

Приложение циклически отключает и включает питание PoE на выбранных портах, проверяет восстановление Ethernet и записывает результаты в CSV. За один запуск тестируется один коммутатор.

| Коммутатор | Тестовые порты | Подключение |
|---|---|---|
| SNR-S5311G-48TX-POE | 1–48 | Telnet, TCP/23 |
| Cisco Catalyst C9200L-24P-4G-E | 1–24 одного участника стека, без SFP | Telnet, TCP/23 |

> **Для Cisco запустите приложение из исходников или соберите новый EXE.** Файл `dist/tkinter_app.exe` в репозитории собран до добавления Cisco и поддерживает только SNR.

## Запуск из исходников

Выполняйте команды из каталога проекта, где находится `main.py`. Для графического интерфейса нужны Python с Tkinter и рабочий стол. Рекомендуемые версии Python — 3.12 или 3.13. Для запуска достаточно стандартной библиотеки Python. Файл `requirements.txt` нужен для сборки EXE.

### Windows 10/11 · PowerShell

Установите Python с компонентами Tcl/Tk и Python Launcher. Откройте PowerShell в каталоге проекта и выполните

```powershell
py main.py
```

Если Python доступен через команду `python`, можно использовать `python main.py`.

### Linux · Ubuntu / Debian

Установите Python, Tkinter и системную утилиту `ping`. Команды установки достаточно выполнить один раз.

```bash
sudo apt update
sudo apt install python3 python3-tk iputils-ping
python3 main.py
```

Если возникает ошибка `no display name`, запустите приложение из графического сеанса. Для запуска без окна см. [режим командной строки](#запуск-без-окна).

## Первый запуск на стенде

1. Проверьте доступ с ПК к коммутатору по TCP/23 и права на чтение и очистку таблицы MAC, просмотр интерфейсов и управление PoE. Используйте изолированную сеть стенда, поскольку [Telnet передаёт пароли открытым текстом](https://www.cisco.com/c/en/us/td/docs/ios/sec_user_services/configuration/guide/12_4/sec_securing_user_services_12-4_book/sec_ssh_term_line.html).
2. В **Switch model** выберите модель. Смена модели сбрасывает выбор портов, адрес и данные входа. Заполните **PoE switch host**, **Username** и **Password**.
3. Для Cisco проверьте **Stack member**. Для порта `Gi1/0/7` укажите участника `1` и выберите порт `7`. Заполните **Enable password**, только если коммутатор запрашивает пароль после команды `enable`.
4. Оставьте **один выделенный тестовый порт** и установите **Iterations** в `2`. При первом запуске SNR без сохранённой конфигурации отмечены все 48 портов. Исключите порт управления, аплинки и порты с рабочим оборудованием.
5. Нажмите **Start**. Перед основным циклом приложение очистит динамические MAC на выбранных портах, включит PoE и дождётся загрузки устройств. Следите за сообщениями в **Logs**. Для остановки нажмите **Stop** и дождитесь `Process finished.`.

**После штатного завершения** питание на успешно проверенных портах последнего цикла остаётся выключенным. При остановке или ошибке на Cisco приложение пытается восстановить исходный режим PoE затронутых портов. На SNR остановка основного цикла оставляет питание в текущем состоянии. Если журнал сообщает `Check ports manually`, проверьте перечисленные порты на коммутаторе.

### Особенности Cisco

- Поддерживаются режимы `power inline auto` и `power inline never` без индивидуальных лимитов мощности. Приложение проверяет фактическое питание через `show power inline`, а линк через `show interfaces status`.
- **Не запускайте этот цикл с питаемыми устройствами производства Cisco.** [Cisco предупреждает](https://www.cisco.com/c/en/us/td/docs/switches/lan/catalyst9200/software/release/17-15/configuration_guide/int_hw/b_1715_int_and_hw_9200_cg/configuring_poe.html), что команда `power inline never` для такой нагрузки может привести к состоянию `err-disabled`.
- Если после трёх попыток с интервалом 10 секунд нет MAC хотя бы на одном выбранном порту, тест остановится. Проверьте, передаёт ли устройство трафик после загрузки. Для порта 7 можно выполнить `show mac address-table dynamic interface Gi1/0/7`. Ожидается один уникальный динамический MAC. Восстановление через `shutdown` на Cisco отключено до проверки на стенде.

### Особенности SNR

Если приложение не нашло MAC и задан **Device default IP**, оно временно отключит Ethernet на всех выбранных портах и по очереди включит порты без MAC. ПК попробует подключиться к тестируемому устройству по TCP/23. После процедуры приложение попытается вернуть исходное административное состояние портов. Чтобы пропустить этот этап, оставьте **Device default IP** пустым.

## Время и результаты

| Поле | По умолчанию | Назначение |
|---|---:|---|
| Iterations | 500 | Число итераций |
| Power off duration | 10 с | Пауза между итерациями |
| Power on duration | 70 с | Ожидание загрузки устройства |
| Iteration time limit | 80 с | На проверку линка остаётся 80 − 70 = 10 с. Лимит должен превышать время загрузки |
| Extra time limit | 300 с | Порог исключения порта, который не восстановил линк. Отсчитывается от начала неудачной итерации |

В локальном режиме результаты появляются в `out/data_ГГГГ-ММ-ДД_ЧЧ-ММ-СС/` относительно каталога запуска. Файл `log_data.txt` содержит журнал, а `csv_data.csv` — вычисленные по MAC серийные номера, статусы `UP`/`DOWN` и число успешных итераций. В раздел `bad_devices` попадают порты, у которых число успешных проверок меньше заданного числа итераций.

Окно сохраняет последние настройки в `%APPDATA%\EthUpDownSnr\last_config.json` на Windows и `~/EthUpDownSnr/last_config.json` на Linux. Конфигурации без `switch_model` открываются как SNR. Пароли Cisco не сохраняются. В профиле SNR пароль сохраняется открытым текстом.

## Запуск без окна

Запустите `eth_up_down_snr.py` с переменной окружения `FORM_DATA_JSON`, содержащей JSON целиком. Скрипт не читает настройки окна. Ниже пример для одного порта Cisco. Замените адрес и данные входа значениями стенда в локальном файле `config.local.json`. Не добавляйте файл с паролями в Git.

```json
{
  "devices_config": {
    "switch_model": "cisco_c9200l_24p_4g_e",
    "poe_switch_host": "192.0.2.10",
    "username": "tester",
    "password": "",
    "enable_password": "",
    "stack_member": 1,
    "ports": [7]
  },
  "test_config": {
    "iteration_number": 2,
    "power_off_duration": 10,
    "power_on_duration": 70,
    "iteration_time_limit": 80,
    "extra_time_limit": 300
  }
}
```

Для SNR задайте `"switch_model": "snr_s5311g_48tx_poe"`. Вместо `stack_member` и `enable_password` при необходимости задайте `device_default_ip`.

**Windows PowerShell**

```powershell
$config = Get-Content -Raw -Encoding UTF8 .\config.local.json -ErrorAction Stop
if ([string]::IsNullOrWhiteSpace($config)) { throw "Empty config.local.json" }
$env:FORM_DATA_JSON = $config
try { py .\eth_up_down_snr.py } finally { Remove-Item Env:FORM_DATA_JSON }
```

**Linux**

```bash
config="$(cat config.local.json)" && [ -n "$config" ] && FORM_DATA_JSON="$config" python3 eth_up_down_snr.py
```

## Сборка EXE на Windows

Для сборки нужна команда `py`. Скрипт `build.bat` перед сборкой удаляет каталоги `build` и `dist` вместе с содержимым. Если нужен прежний EXE, заранее сохраните его вне этих каталогов.

```powershell
py -m pip install -r requirements.txt
.\build.bat
.\dist\tkinter_app.exe
```

## Автотесты

На Windows выполните `py -m unittest discover -v`, на Linux — `python3 -m unittest discover -v`. Тесты имитируют коммутаторы и не переключают питание на стенде. Без Tkinter или графического сеанса проверки окна пропускаются.
