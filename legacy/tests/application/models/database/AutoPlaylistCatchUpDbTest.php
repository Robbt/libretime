<?php

/**
 * Tests for the on-air catch-up pass in AutoPlaylistManager: an instance
 * whose auto-playlist build window elapsed while it was already live
 * (starts < now < ends) must still be filled, because playout asks for
 * media the moment the show is on air and the scheduled-shows UI has
 * nothing to render while it stays empty.
 *
 * Regression for the seed-race / post-downtime dead-air class: the
 * (now, now+lead) window is one-shot; an instance created inside its own
 * start, or revived after downtime covering its window, currently never
 * gets a build pass.
 *
 * @internal
 *
 * @coversNothing
 */
class AutoPlaylistCatchUpDbTest extends Zend_Test_PHPUnit_DatabaseTestCase
{
    private $_connectionMock;

    public function setUp(): void
    {
        TestHelper::installTestDatabase();
        TestHelper::setupZendBootstrap();
        parent::setUp();

        // analyzed media carry cue points; without them the scheduler
        // computes zero-length insertions. Normalize the seeded files to
        // full-length plays (they are 00:01:00 each in the dataset) and
        // scrub state the dataset does not own - on the TEST's own DB
        // adapter: the dbunit fixture lives in the Zend_Db connection's
        // transaction, invisible to a parallel Propel connection.
        $adapter = $this->getConnection()->getConnection();
        $adapter->exec("UPDATE cc_files
                SET cuein = '00:00:00', cueout = length");
        $adapter->exec('
            DELETE FROM cc_schedule;
            DELETE FROM cc_playlistcontents;
            DELETE FROM cc_blockcontents;
            DELETE FROM cc_blockcriteria;
            DELETE FROM cc_block;
            DELETE FROM cc_playlist;
            UPDATE cc_show_instances
               SET autoplaylist_built = false, modified_instance = false,
                   time_filled = \'00:00:00\', last_scheduled = NULL;
            UPDATE cc_files SET lptime = NULL');

        // a table rebuilt underneath Propel's process-wide instance pool
        // makes the build selectors answer from stale memory; caching off
        Propel::disableInstancePooling();

        // pin the population horizon well ahead: the instance-extender's
        // SERIALIZABLE top-up transaction is a separate subject (and its
        // rollback bleeds across the test transaction) - these tests are
        // about who gets BUILT, not who gets created
        Application_Model_Preference::SetShowsPopulatedUntil(
            new DateTime('+60 days', new DateTimeZone('UTC')));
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
        return new PHPUnit_Extensions_Database_DataSet_YamlDataSet(
            __DIR__ . '/datasets/seed_block_lptime.yml'
        );
    }

    /**
     * Build a real block -> playlist -> auto-playlist chain through the
     * same model entry points the UI uses.
     */
    private function makeAutoPlaylistShow(int $showId): CcShow
    {
        $block = new Application_Model_Block();
        $block->setName('CatchUp Test Block');
        $blockId = $block->getId();
        Propel::getConnection(CcBlockPeer::DATABASE_NAME)
            ->exec("UPDATE cc_block SET creator_id = 1 WHERE id = {$blockId}");
        $block->saveSmartBlockCriteria([
            ['name' => 'sp_type', 'value' => '0'],
            ['name' => 'sp_limit_value', 'value' => '10'],
            ['name' => 'sp_limit_options', 'value' => 'items'],
            ['name' => 'sp_sort_options', 'value' => 'random'],
            ['name' => 'sp_repeat_tracks', 'value' => '0'],
            ['name' => 'sp_overflow_tracks', 'value' => '1'],
            ['name' => 'sp_criteria_field_0_0', 'value' => 'genre'],
            ['name' => 'sp_criteria_modifier_0_0', 'value' => 'is'],
            ['name' => 'sp_criteria_value_0_0', 'value' => 'test'],
        ]);

        $playlist = new CcPlaylist();
        $playlist->setDbName('CatchUp Test PL')
            ->setDbCreatorId(1)
            ->setDbMtime(new DateTime('now', new DateTimeZone('UTC')))
            ->setDbUtime(new DateTime('now', new DateTimeZone('UTC')))
            ->save();
        $link = new CcPlaylistcontents();
        $link->setDbPlaylistId($playlist->getDbId())
            ->setDbBlockId($blockId)
            ->setDbType(2)
            ->setDbPosition(0)
            ->save();

        $show = CcShowQuery::create()->findPk($showId);
        $show->setDbHasAutoPlaylist(true)
            ->setDbAutoPlaylistId($playlist->getDbId())
            ->setDbAutoPlaylistRepeat(false)
            ->save();

        return $show;
    }

    private function makeInstance(int $showId, string $starts, string $ends, ?int $id = null): CcShowInstances
    {
        // the seed dataset already owns instance id 1 - move it rather than
        // collide with it; genuinely new instances take a high id
        $instance = $id === null ? CcShowInstancesQuery::create()->findPk(1) : new CcShowInstances();
        if ($instance->isNew()) {
            // seed dataset rows carry explicit ids; sync the sequence before
            // inserting genuinely new ones
            Propel::getConnection()->exec(
                "SELECT setval('cc_show_instances_id_seq',
                               (SELECT COALESCE(max(id), 0) + 10 FROM cc_show_instances))");
        }
        $instance->setDbShowId($showId);
        $instance->setDbStarts($starts)
            ->setDbEnds($ends)
            ->setDbTimeFilled('00:00:00')
            ->setDbRecord(0)
            ->setDbRebroadcast(0)
            ->setDbAutoPlaylistBuilt(false)
            ->setDbModifiedInstance(false)
            ->setDbCreated(new DateTime('now', new DateTimeZone('UTC')))
            ->save();

        return $instance;
    }

    /**
     * The live instance (started an hour ago, ends in an hour) is invisible
     * to the upcoming window but must not stay empty: playout is inside it
     * right now. Catch-up = build it this pass.
     */
    public function testOnAirUnbuiltInstanceIsCaughtUp(): void
    {
        TestHelper::loginUser();

        $show = $this->makeAutoPlaylistShow(1);
        $utc = new DateTimeZone('UTC');
        $instance = $this->makeInstance(
            $show->getDbId(),
            (new DateTime('-1 hour', $utc))->format('Y-m-d H:i:s'),
            (new DateTime('+1 hour', $utc))->format('Y-m-d H:i:s')
        );

        AutoPlaylistManager::buildAutoPlaylist();

        $instance->reload();
        $items = CcScheduleQuery::create()
            ->filterByDbInstanceId($instance->getDbId())
            ->find();

        $this->assertNotEmpty($items,
            'an instance on air right now must be filled by the catch-up pass');
        $future = 0;
        $now = (new DateTime('now', new DateTimeZone('UTC')))->format('Y-m-d H:i:s');
        foreach ($items as $item) {
            fwrite(STDERR, sprintf("FLAKE en=%s cue=%s\n", $item->getDbEnds(),
                implode(',', $this->getConnection()->getConnection()->query(
                    "SELECT cuein, cueout FROM cc_files WHERE id = {$item->getDbFileId()}")->fetch())));
            if ((string) $item->getDbEnds() > $now) {
                ++$future;
            }
        }
        $this->assertGreaterThan(0, $future,
            'catch-up must leave media that still has airtime ahead of it');
        $this->assertTrue($instance->getDbAutoPlaylistBuilt(),
            'a caught-up instance is built like any other');
    }

    /**
     * Catch-up is for shows the station still intends to air, not for
     * rewriting history: an instance that ended before now stays untouched.
     */
    public function testFullyPastInstanceIsNotCaughtUp(): void
    {
        TestHelper::loginUser();

        $show = $this->makeAutoPlaylistShow(1);
        $utc = new DateTimeZone('UTC');
        $instance = $this->makeInstance(
            $show->getDbId(),
            (new DateTime('-5 hours', $utc))->format('Y-m-d H:i:s'),
            (new DateTime('-3 hours', $utc))->format('Y-m-d H:i:s'),
            999
        );

        AutoPlaylistManager::buildAutoPlaylist();

        $instance->reload();
        $this->assertCount(0, CcScheduleQuery::create()
            ->filterByDbInstanceId($instance->getDbId())->find());
        $this->assertFalse($instance->getDbAutoPlaylistBuilt(),
            'a show whose window elapsed entirely must stay out of scope');
    }

    /**
     * The repair-in-a-panic path: an operator notices the dead air and adds
     * a track manually. Catch-up deliberately steps aside: once a live
     * instance has ANY scheduled media the show is operator-owned (same
     * spirit as modified_instance), so the pass neither extends it, nor
     * re-times the manual track, nor latches built. Races with the
     * scheduler's after-anchor logic are exactly why.
     */
    public function testManualAddHandsTheInstanceToTheOperator(): void
    {
        TestHelper::loginUser();

        $show = $this->makeAutoPlaylistShow(1);
        $utc = new DateTimeZone('UTC');
        $instance = $this->makeInstance(
            $show->getDbId(),
            (new DateTime('-1 hour', $utc))->format('Y-m-d H:i:s'),
            (new DateTime('+1 hour', $utc))->format('Y-m-d H:i:s')
        );

        $si = new Application_Model_ShowInstance($instance->getDbId());
        $si->addFileToShow(101, false);

        AutoPlaylistManager::buildAutoPlaylist();

        $instance->reload();
        $this->assertFalse($instance->getDbAutoPlaylistBuilt(),
            'a manually repaired instance is left to the operator');
        $items = CcScheduleQuery::create()
            ->filterByDbInstanceId($instance->getDbId())
            ->find();
        $this->assertCount(1, $items,
            'catch-up neither extends nor overwrites operator-added media');
        $this->assertEquals(101, intval($items[0]->getDbFileId()));
    }

    /**
     * The DJ workflow, untouched by catch-up: a FUTURE instance the DJ
     * prepopulated with a station ID still gets its auto-playlist built -
     * the jingle stays first at the top of the show, autoplay media
     * continues after it, the instance latches built. This is the historic
     * "autoload loads on top of (sometimes over) what the DJ left"
     * behavior and must not change.
     */
    public function testDjPrepopulatedFutureInstanceStillBuildsNormally(): void
    {
        TestHelper::loginUser();

        $show = $this->makeAutoPlaylistShow(1);
        $utc = new DateTimeZone('UTC');
        $starts = (new DateTime('+30 minutes', $utc))->format('Y-m-d H:i:s');
        $instance = $this->makeInstance(
            $show->getDbId(),
            $starts,
            (new DateTime('+90 minutes', $utc))->format('Y-m-d H:i:s')
        );

        // DJ drops a station ID at the top of the upcoming hour
        $si = new Application_Model_ShowInstance($instance->getDbId());
        $si->addFileToShow(101, false);

        AutoPlaylistManager::buildAutoPlaylist();

        $instance->reload();
        $this->assertTrue($instance->getDbAutoPlaylistBuilt(),
            'future prepopulated instances keep building through the upcoming window');

        $items = CcScheduleQuery::create()
            ->filterByDbInstanceId($instance->getDbId())
            ->orderByDbPosition()
            ->find();
        $this->assertGreaterThan(1, count($items),
            'auto-playlist media loads onto the DJ-prepopulated show as before');
        $this->assertEquals(101, intval($items[0]->getDbFileId()),
            'the station ID stays at the top of the show');
        $this->assertEquals($starts, substr($items[0]->getDbStarts(), 0, 19),
            'the DJ slot keeps its scheduled time - no clamping of future content');
        foreach (array_slice(iterator_to_array($items), 1) as $item) {
            $this->assertGreaterThanOrEqual($items[0]->getDbEnds(), $item->getDbStarts(),
                'auto-loaded media chains after the jingle');
        }
    }
}
