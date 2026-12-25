from core.onboarding_resources import SECTIONS, utf16_length
from cogs.staff_onboarding_commands import OnboardingPreviewView, onboarding_preview_pages


def test_preview_paginates_all_sections_and_checklist_without_truncation():
    row={key:(('😀 resource text\n')*300) for key,_ in SECTIONS}
    tasks=[{'title':f'Task {i} · 🧭','required':i%2==0} for i in range(40)]
    pages=onboarding_preview_pages('Mentor',row,tasks)
    assert len(pages)>len(SECTIONS)+1
    assert all(utf16_length(page)<=2000 for page in pages)
    for key,title in SECTIONS:
        assert any(f'**{title} · part ' in page for page in pages)
        combined=''.join(page.split('\n',1)[1] for page in pages if f'**{title} · part ' in page)
        assert combined=='😀 resource text\n'*300
    checklist='\n'.join(f"{'Required' if task['required'] else 'Optional'} · {task['title']}" for task in tasks)
    combined=''.join(page.split('\n',1)[1].split('\n\nRequired tasks gate completion',1)[0] for page in pages if page.startswith('**Checklist · part '))
    assert combined==checklist


def test_preview_explains_empty_content_and_no_tasks():
    pages=onboarding_preview_pages('New role',{key:'' for key,_ in SECTIONS},[])
    assert 'does not create messages' in pages[0]
    assert any('(No content configured.)' in page for page in pages)
    assert any('No checklist tasks configured.' in page for page in pages)
    view=OnboardingPreviewView(object(),1,2,pages)
    assert view.timeout==300
    assert view.previous.disabled and not view.next.disabled
