<?php

/**
 * Regression tests for the sequential "repeat until full" filler in
 * Application_Model_Block::getListOfFilesUnderLimit().
 *
 * With a time limit, overflow disabled and repeat enabled, the filler
 * loop (introduced by CC-4639 in 2012) kept picking a random accepted
 * track and silently doing nothing forever once no accepted track fit
 * the remaining time: $isFull() demands totalTime > blockTime strictly,
 * while $addTrack — with overflow off — caps the total AT the limit.
 * The sibling random-sort branch has always had the missing exit
 * (remaining time vs shortest track); these tests port it and pin it.
 *
 * NOTE: on the pre-fix code these tests do not fail red — they hang.
 * Run them under `timeout` (see PR testing notes: exit 124 demonstrates
 * the deadlock).
 *
 * @internal
 *
 * @coversNothing
 */
class BlockRepeatFillerDbTest extends Zend_Test_PHPUnit_DatabaseTestCase
{
    private $_connectionMock;

    public function setUp(): void
    {
        TestHelper::installTestDatabase();
        TestHelper::setupZendBootstrap();
        parent::setUp();
    }

    public function getConnection()
    {
        if ($this->_connectionMock == null) {
            $config = TestHelper::getDbZendConfig();
            $connection = Zend_Db::factory('pdo_pgsql', $config);
            $this->_connectionMock = $this->createZendDbConnection(
                $connection,
                'airtimeunittests'
            );
            Zend_Db_Table_Abstract::setDefaultAdapter($connection);
        }

        return $this->_connectionMock;
    }

    public function getDataSet()
    {
        return new PHPUnit_Extensions_Database_DataSet_YamlDataSet(__DIR__ . '/datasets/seed_files.yml');
    }

    private function setLastPlayedOrder(array $fileIds): void
    {
        CcFilesPeer::clearInstancePool();
        $lastPlayed = new DateTime('2020-01-01 00:00:00', new DateTimeZone('UTC'));
        foreach ($fileIds as $fileId) {
            $file = CcFilesQuery::create()->findPk($fileId);
            $file->setDbCuein('00:00:00')
                ->setDbCueout($file->getDbLength())
                ->setDbLPtime(clone $lastPlayed)
                ->save();
            $lastPlayed->modify('+1 hour');
        }
    }

    private function fillerCriteria(int $minutes): array
    {
        return [
            ['name' => 'sp_type', 'value' => 0],
            ['name' => 'sp_repeat_tracks', 'value' => 1],
            ['name' => 'sp_sort_options', 'value' => 'leastrecentplay'],
            ['name' => 'sp_limit_value', 'value' => $minutes],
            ['name' => 'sp_limit_options', 'value' => 'minutes'],
            ['name' => 'sp_overflow_tracks', 'value' => 0],
            ['name' => 'sp_criteria_field_0_0', 'value' => 'label'],
            ['name' => 'sp_criteria_modifier_0_0', 'value' => 'contains'],
            ['name' => 'sp_criteria_value_0_0', 'value' => 'nada'],
        ];
    }

    /**
     * Deadlock configuration: the 4:00 block is filled exactly (1:30 +
     * 1:30 + 1:00), so the remaining gap fits none of the accepted
     * tracks and the filler has nothing left to do.
     *
     * Pre-fix: getListOfFilesUnderLimit() never returns.
     */
    public function testRepeatFillerTerminatesWhenNothingFits(): void
    {
        TestHelper::loginUser();

        $this->setLastPlayedOrder([3, 4, 5, 1, 6, 7, 2]);

        $block = new Application_Model_Block();
        $block->saveSmartBlockCriteria($this->fillerCriteria(4));

        $ids = array_map(fn (array $t): int => $t['id'], $block->getListOfFilesUnderLimit());

        $this->assertNotEmpty($ids, 'block should schedule its accepted tracks and return');
    }

    /**
     * The fix must not kill the feature: with a 2:00 limit and a 1:00
     * track accepted (no other candidate fits the leftover minute), the
     * filler should repeat the track exactly once — hitting the limit —
     * and then terminate.
     *
     * Pre-fix: the first two additions happen, then the loop picks the
     * 1:00 track forever into a zero-second gap.
     */
    public function testRepeatFillerStillFillsAndThenTerminates(): void
    {
        TestHelper::loginUser();

        // id 1 (1:00) least recently played; id 2 (5:00) exceeds the
        // block; ids 3-7 (1:30) do not fit the remaining time.
        $this->setLastPlayedOrder([1, 2, 3, 4, 5, 6, 7]);

        $block = new Application_Model_Block();
        $block->saveSmartBlockCriteria($this->fillerCriteria(2));

        $ids = array_map(fn (array $t): int => $t['id'], $block->getListOfFilesUnderLimit());

        $this->assertSame([1, 1], $ids, 'the 1:00 track should be scheduled once and repeated once');
    }
}
