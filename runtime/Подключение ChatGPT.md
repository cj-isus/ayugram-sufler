# Личный план ChatGPT

Суфлёр для Windows использует официальный Sign in with ChatGPT для локального персонального приложения. При первом подключении откроется браузер. Выберите свою учётную запись и дайте «Умник Суфлёр» разрешение использовать план. Доступность моделей и лимиты зависят от тарифа и настроек выбранной учётной записи. [Документация OpenAI](https://developers.openai.com/siwc/token-sharing-open-source) · [Управление лимитами](https://chatgpt.com/settings/usage)

Для запуска из корня проекта нужен Python 3.11 для Windows с библиотеками из `runtime/plan-requirements.txt`. Если они отсутствуют, установите их в своё окружение командой `python -m pip install -r runtime/plan-requirements.txt`.

```powershell
python -X utf8 runtime/plan_client.py status
python -X utf8 runtime/plan_client.py login
python -X utf8 runtime/plan_client.py ask --prompt "Предложи короткий вопрос, который поможет согласовать дату моей поездки."
python -X utf8 runtime/plan_client.py logout
```

`ask` также принимает запрос в UTF-8 через стандартный ввод. Для работы приложения доступны `plan_status()`, `login()`, `generate_suggestion(prompt, *, instructions=None)` и `logout()`. Прежний вызов только с текстом поддерживается. В `instructions` передаются правила самого приложения, в `prompt` — вопрос пользователя и выбранные им примеры. Статус `connected` подтверждает наличие локального разрешения. Фактический ответ модели подтверждается при успешном вызове `ask`.

Клиент получает доступные модели через `GET /v1/models` и берёт `slug` первой модели из массива `models` с `visibility: list` в порядке, заданном сервером. Для генерации используется потоковый `POST /v1/responses` с параметрами `store: false`, `stream: true` и отдельным полем `instructions`, когда оно задано. Ответ готов после события `response.completed`. [Модели и генерация](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference) · [Ограничения подключения](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)

Запрос идёт с компьютера непосредственно в OpenAI. Вызов модели получает только указанный приложением текст, без файлов, инструментов и прежних разговоров. Приложение использует Windows DPAPI для защиты собственного разрешения и хранит его в пользовательской папке LocalAppData. При выходе оно отзывает свой сеанс и удаляет локальные токены. Статус, имя модели и доступность сервиса проверяются независимо от открытого приложения Codex.

Вызывайте генерацию по действию владельца подключения. Чужие входящие сообщения могут показать локальное приглашение воспользоваться суфлёром. [Условия использования плана, раздел 3.1](https://openai.com/policies/sign-in-with-chatgpt-terms/)

## Если на странице OpenAI появился `3p_login_workspace_scope_denied`

Проверьте, с каким пространством ChatGPT вы соединяете Суфлёр. При повторном входе OpenAI использует пространство ранее выданной регистрации и может пропустить экран выбора. Выданный идентификатор приложения сам по себе не подтверждает доступ к плану. [Повторный вход и выбор пространства](https://developers.openai.com/siwc/token-sharing-open-source/sign-in)

Если вы используете Business, попросите администратора проверить доступ приложения и разрешение **Use ChatGPT plan**. Если отказ появился в нужном личном пространстве или администратор уже подтвердил доступ, для обращения в поддержку пригодятся название приложения «Умник Суфлёр», тип пространства, код ошибки, время с часовым поясом и `request_id` с экрана OpenAI. [Проверка доступа к плану](https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites) · [Поддержка OpenAI](https://help.openai.com/en/articles/6614161-how-can-i-contact-support)
