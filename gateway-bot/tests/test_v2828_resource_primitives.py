import unittest
from core.onboarding_resources import chunks_by_units,parts_for,utf16_length,marker
from cogs.staff_training import resource_page

class LongResourceTests(unittest.TestCase):
    def test_unicode_chunks_preserve_every_character_and_discord_limit(self):
        text=('🐝🦊 hello\n'*1700)+'   '
        chunks=chunks_by_units(text,1600)
        self.assertEqual(''.join(chunks),text)
        self.assertTrue(all(utf16_length(chunk)<=1600 for chunk in chunks))
        row={k:'' for k in ('welcome','guide','rules','training','responsibilities','support')};row['rules']=text
        parts=parts_for(row,123,456)
        self.assertTrue(all(utf16_length(value)<=2000 for value in parts.values()))
        rebuilt=''.join(value.split('\n',1)[1].rsplit('\n\n-# ',1)[0] for value in parts.values())
        self.assertEqual(rebuilt,text)
        self.assertTrue(parts[('rules',0)].endswith(marker(123,456,'rules',0)))
    def test_training_pagination_preserves_content(self):
        text='🐝 abc\n'*1300;cfg={'rules':text}
        _,count=resource_page(cfg,'rules',0)
        pages=[resource_page(cfg,'rules',i)[0].description for i in range(count)]
        self.assertGreater(count,1);self.assertEqual(''.join(pages),text)
